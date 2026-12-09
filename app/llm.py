"""模型调用：DashScope OpenAI 兼容接口（openai SDK + tenacity 重试）。"""
import threading, time

from openai import (APIConnectionError, APIStatusError, APITimeoutError, InternalServerError,
                    OpenAI, RateLimitError)
from tenacity import Retrying, retry_if_exception_type, stop_after_attempt, wait_exponential

from . import config


class LLMError(RuntimeError):
    pass


_RETRYABLE = (APIConnectionError, APITimeoutError, RateLimitError, InternalServerError)

_lock = threading.Lock()
_USAGE = {'calls': 0, 'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0}
_CALLS = []
_CLIENT = {}


def reset_usage():
    with _lock:
        for k in _USAGE:
            _USAGE[k] = 0
        _CALLS.clear()


def usage():
    with _lock:
        return dict(_USAGE)


def calls():
    """本次运行内的逐次模型调用记录（模型、耗时、token、是否成功）。"""
    with _lock:
        return list(_CALLS)


def _record(model, started, resp=None, error=''):
    u = (resp or {}).get('usage') or {}
    item = {'model': model, 'seconds': round(time.time() - started, 2), 'ok': not error,
            'prompt_tokens': int(u.get('prompt_tokens') or 0),
            'completion_tokens': int(u.get('completion_tokens') or 0),
            'error': error}
    with _lock:
        _CALLS.append(item)
        if not error:
            _USAGE['calls'] += 1
            _USAGE['prompt_tokens'] += item['prompt_tokens']
            _USAGE['completion_tokens'] += item['completion_tokens']
            _USAGE['total_tokens'] += int(u.get('total_tokens') or 0)


def _client():
    key = (config.BASE_URL, config.API_KEY)
    if _CLIENT.get('key') != key:
        _CLIENT['client'] = OpenAI(base_url=config.BASE_URL, api_key=config.API_KEY,
                                   max_retries=0)
        _CLIENT['key'] = key
    return _CLIENT['client']


def _describe(e):
    if isinstance(e, APIStatusError):
        body = ''
        try:
            body = e.response.text[:300]
        except Exception:
            body = ''
        return f'HTTP {e.status_code}: {body}'
    return f'{type(e).__name__}: {e}'


def probe(base_url=None, api_key=None, model=None, timeout=None):
    """用指定（或当前）连接参数发送一次最小请求，供部署时验证 Key 是否可用。"""
    base = (base_url or config.BASE_URL).rstrip('/')
    key = api_key or config.API_KEY
    name = model or config.MODEL
    if not key:
        raise LLMError('未填写模型 API Key')
    client = OpenAI(base_url=base, api_key=key, max_retries=0)
    started = time.time()
    resp = client.chat.completions.create(
        model=name, messages=[{'role': 'user', 'content': '回复OK'}],
        max_tokens=8, temperature=0, timeout=timeout or config.TIMEOUT)
    data = resp.model_dump()
    return {'model': data.get('model') or name, 'seconds': round(time.time() - started, 1),
            'reply': ((data.get('choices') or [{}])[0].get('message') or {}).get('content', '')[:40]}


def chat(messages, tools=None, model=None, max_tokens=1500, temperature=None, timeout=None):
    if not config.LLM_ENABLED:
        raise LLMError('未配置模型 API Key')
    name = model or config.MODEL
    kwargs = {'model': name, 'messages': messages, 'max_tokens': max_tokens,
              'temperature': config.TEMPERATURE if temperature is None else temperature,
              'timeout': timeout or config.TIMEOUT}
    if tools:
        kwargs['tools'] = tools
        kwargs['tool_choice'] = 'auto'
    started = time.time()
    retrying = Retrying(stop=stop_after_attempt(max(1, config.RETRIES)),
                        wait=wait_exponential(multiplier=2, min=2, max=10),
                        retry=retry_if_exception_type(_RETRYABLE), reraise=True)
    try:
        for attempt in retrying:
            with attempt:
                resp = _client().chat.completions.create(**kwargs)
    except Exception as e:
        last = _describe(e)
        _record(name, started, error=last)
        raise LLMError(last) from e
    data = resp.model_dump()
    _record(name, started, resp=data)
    return data
