"""OCR 引擎单例：模型只加载一次，避免每个质控任务重复占用内存。"""
import threading

_init_lock = threading.Lock()
_run_lock = threading.Lock()
_engine = None


def get_engine():
    global _engine
    if _engine is None:
        with _init_lock:
            if _engine is None:
                from rapidocr_onnxruntime import RapidOCR
                _engine = RapidOCR()
    return _engine


def recognize(img):
    """串行调用 OCR（模型推理非线程安全），返回原始结果列表。"""
    with _run_lock:
        res, _ = get_engine()(img)
    return res


def to_text(res):
    return '\n'.join(txt for _, txt, _ in (res or []))


def image_to_text(img):
    return to_text(recognize(img))
