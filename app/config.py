"""系统配置：路径、模型接入、常量。"""
import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_DIR = os.path.join(BASE_DIR, 'app')
STATIC_DIR = os.path.join(APP_DIR, 'static')
DATA_DIR = os.path.join(BASE_DIR, 'data')
CASES_DIR = os.path.join(DATA_DIR, 'cases')
UPLOAD_DIR = os.path.join(DATA_DIR, 'uploads')
CONTRACTS_DIR = os.path.join(DATA_DIR, 'contracts')
DB_PATH = os.path.join(DATA_DIR, 'qc.db')
LEGACY_OCR_DIR = os.path.join(BASE_DIR, 'ocr')
RULES_DIR = os.path.join(DATA_DIR, 'rules')
SETTINGS_PATH = os.path.join(DATA_DIR, 'settings.json')
AUTH_SECRET_PATH = os.path.join(DATA_DIR, 'secret.key')
SESSION_HOURS = 8
DEFAULT_ADMIN_USER = 'admin'
DEFAULT_ADMIN_PASSWORD = os.environ.get('MRQC_ADMIN_PASSWORD', 'admin123')

for d in (DATA_DIR, CASES_DIR, UPLOAD_DIR, CONTRACTS_DIR, RULES_DIR):
    os.makedirs(d, exist_ok=True)


def load_env():
    env = {}
    p = os.path.join(BASE_DIR, '.env')
    if os.path.exists(p):
        for line in open(p, encoding='utf-8'):
            line = line.strip()
            if line and '=' in line and not line.startswith('#'):
                k, v = line.split('=', 1)
                env[k.strip()] = v.strip()
    return env


def _load_settings():
    import json
    if os.path.exists(SETTINGS_PATH):
        try:
            return json.load(open(SETTINGS_PATH, encoding='utf-8'))
        except Exception:
            return {}
    return {}


ENV = load_env()
SETTINGS = _load_settings()
# 设置文件里显式写入 api_key（含空值）后，以文件为准；否则回退到 .env
if 'api_key' in SETTINGS:
    API_KEY = SETTINGS.get('api_key') or ''
else:
    API_KEY = ENV.get('QC_API_KEY') or ENV.get('DASHSCOPE_API_KEY_USER') or ''
BASE_URL = (SETTINGS.get('base_url') or ENV.get('QC_BASE_URL') or ENV.get('DASHSCOPE_BASE_URL')
            or 'https://dashscope.aliyuncs.com/compatible-mode/v1').rstrip('/')
MODEL = SETTINGS.get('model') or ENV.get('QC_MODEL') or 'qwen3.6-27b'
# 登录鉴权开关：默认关闭（交付演示免登录）；设置 .env 中 MRQC_AUTH=1 可开启
AUTH_ENABLED = str(ENV.get('MRQC_AUTH') or os.environ.get('MRQC_AUTH') or '0').lower() in ('1', 'true', 'yes')
MAX_ROUNDS = int(ENV.get('QC_MAX_ROUNDS') or 6)
TIMEOUT = int(SETTINGS.get('timeout') or 150)
RETRIES = int(SETTINGS.get('retries') or 3)
TEMPERATURE = float(SETTINGS.get('temperature') if SETTINGS.get('temperature') is not None else 0)
LLM_ENABLED = bool(API_KEY)


def key_source():
    if 'api_key' in SETTINGS:
        return 'settings' if API_KEY else 'none'
    if ENV.get('QC_API_KEY') or ENV.get('DASHSCOPE_API_KEY_USER'):
        return 'env'
    return 'none'


def apply_settings(d):
    """保存并热更新模型配置；api_key 为空表示保留原值，clear_key 为真则清空。"""
    import json
    global API_KEY, BASE_URL, MODEL, TIMEOUT, RETRIES, TEMPERATURE, LLM_ENABLED, SETTINGS
    if d.get('clear_key'):
        API_KEY = ''
    elif d.get('api_key'):
        API_KEY = d['api_key']
    BASE_URL = (d.get('base_url') or BASE_URL).rstrip('/')
    MODEL = d.get('model') or MODEL
    TIMEOUT = int(d.get('timeout') or TIMEOUT)
    RETRIES = int(d.get('retries') or RETRIES)
    TEMPERATURE = float(d.get('temperature') if d.get('temperature') is not None else TEMPERATURE)
    SETTINGS = {'base_url': BASE_URL, 'model': MODEL, 'timeout': TIMEOUT,
                'retries': RETRIES, 'temperature': TEMPERATURE}
    if d.get('clear_key'):
        SETTINGS['api_key'] = ''
    elif d.get('api_key'):
        SETTINGS['api_key'] = API_KEY
    elif 'api_key' in SETTINGS:
        SETTINGS['api_key'] = SETTINGS.get('api_key') or ''
    with open(SETTINGS_PATH, 'w', encoding='utf-8') as f:
        json.dump(SETTINGS, f, ensure_ascii=False, indent=2)
    LLM_ENABLED = bool(API_KEY)
    return public_settings()


def public_settings():
    key = API_KEY or ''
    masked = (key[:4] + '••••' + key[-4:]) if len(key) > 8 else ('已配置' if key else '')
    return {'base_url': BASE_URL, 'model': MODEL, 'timeout': TIMEOUT,
            'retries': RETRIES, 'temperature': TEMPERATURE,
            'has_key': bool(API_KEY), 'api_key_masked': masked,
            'key_source': key_source(), 'llm_enabled': LLM_ENABLED,
            'settings_path': SETTINGS_PATH}

# 评分标准：院内病历质量检查评分规则（2021版配置）
STANDARD = {
    'name': '院内病历质量检查评分规则（2021版配置稿，待院方确认）',
    'full_score': 100,
    'grade_a': 90,
    'grade_c': 80,
    'veto_deduction': 10,
    'note': '当前为系统配置稿，非院方正式评分表。甲级≥90分；乙级80–89.9分；丙级<80分。自动规则不直接触发单项否决，须人工确认确有依据后处理。',
}

# 评分项目：按院表项目归并，合计100分
SECTIONS = [
    {'key': 'homepage', 'name': '病案首页', 'max': 10},
    {'key': 'admission', 'name': '入院记录', 'max': 30},
    {'key': 'course', 'name': '病程记录', 'max': 20},
    {'key': 'surgery', 'name': '围手术期相关记录', 'max': 10},
    {'key': 'discharge', 'name': '出院（死亡）记录', 'max': 6},
    {'key': 'consent', 'name': '知情同意书', 'max': 10},
    {'key': 'consult', 'name': '会诊记录', 'max': 4},
    {'key': 'orders', 'name': '医嘱单及辅助检查', 'max': 4},
    {'key': 'other', 'name': '书写基本要求', 'max': 6},
]
SECTION_MAP = {s['key']: s for s in SECTIONS}


def grade_of_score(score):
    if score >= STANDARD['grade_a']:
        return '甲级'
    if score >= STANDARD['grade_c']:
        return '乙级'
    return '丙级'
