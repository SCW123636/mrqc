"""登录与会话：PBKDF2 口令散列 + HMAC 签名 Cookie（单机院内网部署）。"""
import hashlib, hmac, os, secrets, time
from . import config, db

COOKIE_NAME = 'mrqc_session'


def _secret():
    if os.path.exists(config.AUTH_SECRET_PATH):
        s = open(config.AUTH_SECRET_PATH, 'rb').read().strip()
        if len(s) >= 32:
            return s
    s = secrets.token_bytes(32)
    with open(config.AUTH_SECRET_PATH, 'wb') as f:
        f.write(s)
    return s


def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(8)
    dk = hashlib.pbkdf2_hmac('sha256', (password or '').encode(), salt.encode(), 120000)
    return f'pbkdf2$120000${salt}${dk.hex()}'


def verify_password(password, stored):
    try:
        algo, iterations, salt, digest = stored.split('$')
        if algo != 'pbkdf2':
            return False
        dk = hashlib.pbkdf2_hmac('sha256', (password or '').encode(), salt.encode(), int(iterations))
        return hmac.compare_digest(dk.hex(), digest)
    except Exception:
        return False


def make_token(uid):
    exp = int(time.time()) + config.SESSION_HOURS * 3600
    base = f'{uid}|{exp}'
    sig = hmac.new(_secret(), base.encode(), hashlib.sha256).hexdigest()[:40]
    return f'{base}|{sig}'


def parse_token(token):
    try:
        uid, exp, sig = (token or '').split('|')
        base = f'{uid}|{exp}'
        good = hmac.new(_secret(), base.encode(), hashlib.sha256).hexdigest()[:40]
        if not hmac.compare_digest(good, sig) or int(exp) < time.time():
            return None
        u = db.get_user(uid)
        if not u or u.get('status') != 'active':
            return None
        return u
    except Exception:
        return None


def user_from_request(request):
    return parse_token(request.cookies.get(COOKIE_NAME))


def public_user(u):
    if not u:
        return None
    return {'id': u.get('id'), 'username': u.get('username'),
            'display_name': u.get('display_name') or u.get('username'),
            'role': u.get('role'), 'dept': u.get('dept') or '',
            'must_change': bool(u.get('must_change')), 'last_login_at': u.get('last_login_at')}


def ensure_admin():
    """首次启动创建默认管理员，强制修改初始密码。"""
    if db.list_users():
        return
    db.create_user(config.DEFAULT_ADMIN_USER,
                   hash_password(config.DEFAULT_ADMIN_PASSWORD),
                   display_name='系统管理员', role='admin', must_change=1)
