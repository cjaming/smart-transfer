"""
translator.py — 翻译引擎抽象层
支持: HY-MT 本地大模型、百度通用翻译 API
通过 .env 中 TRANSLATE_ENGINE 切换引擎

注意：所有 HTTP 请求使用 http.client 直连，完全绕过系统代理/WinInet，
确保内网 HY-MT 服务（192.168.x.x）不会被全局代理拦截。
连接默认 keep-alive（线程本地复用），降低 Office 大量短请求的建连开销。
"""
import hashlib
import os
import random
import socket
import json as _json
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse as _urlparse, urlencode as _urlencode
from typing import List

from http_pool import drop_connection, get_connection

# ── HTTP 工具（http.client 直连，完全绕过系统代理/WinInet）──

def _direct_get(url: str, params: dict | None = None, timeout: int = 10) -> dict:
    """直连 GET（可带 query params），返回解析后的 JSON dict"""
    if params:
        url = url + "?" + _urlencode(params)
    p = _urlparse(url)
    path = (p.path or "/") + (("?" + p.query) if p.query else "")
    headers = {"Host": p.netloc, "Connection": "keep-alive"}
    last_err: Exception | None = None
    for _ in range(2):
        conn = get_connection(url, timeout)
        try:
            conn.timeout = timeout
            conn.request("GET", path, headers=headers)
            r = conn.getresponse()
            raw = r.read()
            if r.status >= 400:
                raise Exception(
                    f"HTTP {r.status}: {raw[:200].decode('utf-8', errors='replace')}"
                )
            return _json.loads(raw)
        except Exception as e:  # noqa: BLE001
            last_err = e
            drop_connection(url)
    raise last_err or Exception("GET failed")


def _direct_post(url: str, body: dict, extra_headers: dict | None = None,
                 timeout: int = 60) -> dict:
    """直连 POST JSON，返回解析后的 JSON dict（keep-alive）"""
    p = _urlparse(url)
    body_bytes = _json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {
        "Host": p.netloc,
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": str(len(body_bytes)),
        "Connection": "keep-alive",
    }
    if extra_headers:
        headers.update(extra_headers)
    path = p.path or "/"
    last_err: Exception | None = None
    for _ in range(2):
        conn = get_connection(url, timeout)
        try:
            conn.timeout = timeout
            conn.request("POST", path, body=body_bytes, headers=headers)
            r = conn.getresponse()
            raw = r.read()
            if r.status >= 400:
                raise Exception(
                    f"HTTP {r.status}: {raw[:200].decode('utf-8', errors='replace')}"
                )
            return _json.loads(raw)
        except Exception as e:  # noqa: BLE001
            last_err = e
            drop_connection(url)
    raise last_err or Exception("POST failed")


# ── 语言代码映射 ─────────────────────────────────────────
# 前端语言代码 → 可读名称（供大模型 prompt 使用）
LANG_NAME_MAP = {
    "zh":    "Simplified Chinese",
    "zh-TW": "Traditional Chinese",
    "en":    "English",
    "ja":    "Japanese",
    "ko":    "Korean",
    "fr":    "French",
    "de":    "German",
    "es":    "Spanish",
    "ru":    "Russian",
    "pt":    "Portuguese",
    "it":    "Italian",
    "ar":    "Arabic",
    "auto":  "auto",
}


class TranslateError(Exception):
    """翻译相关可预期错误"""
    pass


class TranslateCancelled(Exception):
    """并行翻译过程中检测到取消"""
    pass


def detect_language(text: str) -> str | None:
    """基于字符范围 + 特征字符的语言检测，供 src=auto 时使用。

    对非拉丁脚本（中/日/韩/阿拉伯/俄语）通过 Unicode 字符范围精确判断；
    对拉丁字母欧洲语言（法/德/西/葡/意/英），通过各语言特有带重音字母或
    高频词特征来区分，降低将法语等误判为英语的概率。
    """
    sample = text[:800]
    if not sample.strip():
        return None

    scores = {
        "zh": 0, "ja": 0, "ko": 0, "ar": 0, "ru": 0,
        "fr": 0, "de": 0, "es": 0, "pt": 0, "it": 0, "en": 0,
    }

    for ch in sample:
        o = ord(ch)
        if 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF:
            scores["zh"] += 2
        elif 0x3040 <= o <= 0x30FF:          # 平假名 + 片假名
            scores["ja"] += 2
        elif 0xAC00 <= o <= 0xD7AF:          # 韩文音节
            scores["ko"] += 2
        elif 0x0600 <= o <= 0x06FF:          # 阿拉伯字母
            scores["ar"] += 2
        elif 0x0400 <= o <= 0x04FF:          # 西里尔字母（俄）
            scores["ru"] += 2
        elif ch.isalpha() and o < 128:
            scores["en"] += 1                # 基础拉丁字母先记作英语，后面特征矫正

    # 欧洲语言特征字符加权（特有重音 / 变音字母）
    # 法语：àâæçèéêëîïœùûü 等
    fr_chars = set("àâæçèéêëîïœùûüÀÂÆÇÈÉÊËÎÏŒÙÛÜ")
    # 德语：äöüßÄÖÜ
    de_chars = set("äöüßÄÖÜ")
    # 西班牙语：áéíóúüñ¡¿ÁÉÍÓÚÜÑ
    es_chars = set("áéíóúüñ¡¿ÁÉÍÓÚÜÑ")
    # 葡萄牙语：ãõâêôàáéíóúçÃÕÂÊÔÀÁÉÍÓÚÇ
    pt_chars = set("ãõâêôàáéíóúçÃÕÂÊÔÀÁÉÍÓÚÇ")
    # 意大利语：àèéìíîòóùúÀÈÉÌÍÎÒÓÙÚ
    it_chars = set("àèéìíîòóùúÀÈÉÌÍÎÒÓÙÚ")

    for ch in sample:
        if ch in fr_chars:
            scores["fr"] += 3
            scores["en"] = max(0, scores["en"] - 1)
        if ch in de_chars:
            scores["de"] += 3
            scores["en"] = max(0, scores["en"] - 1)
        if ch in es_chars:
            scores["es"] += 3
            scores["en"] = max(0, scores["en"] - 1)
        if ch in pt_chars:
            scores["pt"] += 3
            scores["en"] = max(0, scores["en"] - 1)
        if ch in it_chars:
            scores["it"] += 3
            scores["en"] = max(0, scores["en"] - 1)

    best = max(scores, key=scores.get)
    return best if scores[best] > 0 else None


# ──────────────────────────────────────────────────────────
#  工具函数
# ──────────────────────────────────────────────────────────

def chunk_text(text: str, max_len: int = 4500) -> List[str]:
    """将长文本按段落拆分为不超过 max_len 的片段，避免单次请求超限"""
    if len(text) <= max_len:
        return [text]

    chunks, current = [], []
    current_len = 0

    for para in text.split("\n"):
        para_len = len(para) + 1  # +1 for newline
        if current_len + para_len > max_len and current:
            chunks.append("\n".join(current))
            current, current_len = [], 0
        # 单段超限时强制切割
        if para_len > max_len:
            for i in range(0, len(para), max_len):
                chunks.append(para[i:i + max_len])
        else:
            current.append(para)
            current_len += para_len

    if current:
        chunks.append("\n".join(current))

    return chunks


def _office_workers() -> int:
    """Office / 多片段并行度，受 HY-MT 容量约束。"""
    try:
        n = int(os.getenv("OFFICE_TRANSLATE_WORKERS", "4"))
    except ValueError:
        n = 4
    return max(1, min(n, 16))


def translate_many(
    texts: List[str],
    src: str,
    tgt: str,
    *,
    progress_cb=None,
    cancel_check=None,
    workers: int | None = None,
) -> List[str]:
    """并行翻译一批文本，保持输入顺序。空串原样返回。

    用于 DOCX/XLSX/PPTX 等多单元场景；单条失败时保留原文。
    取消时抛出 TranslateCancelled。
    """
    n = len(texts)
    if n == 0:
        return []
    out: List[str] = [""] * n
    todo: list[tuple[int, str]] = [
        (i, t) for i, t in enumerate(texts) if t and t.strip()
    ]
    for i, t in enumerate(texts):
        if not t or not t.strip():
            out[i] = t

    if not todo:
        if progress_cb:
            progress_cb(100)
        return out

    pool = workers if workers is not None else _office_workers()
    done = 0
    total = len(todo)

    def _one(item: tuple[int, str]) -> tuple[int, str]:
        idx, text = item
        if cancel_check and cancel_check():
            raise TranslateCancelled("任务已取消")
        try:
            return idx, translate(text, src, tgt)
        except TranslateCancelled:
            raise
        except Exception:  # noqa: BLE001
            return idx, text

    if pool <= 1 or total == 1:
        for item in todo:
            if cancel_check and cancel_check():
                raise TranslateCancelled("任务已取消")
            idx, text = _one(item)
            out[idx] = text
            done += 1
            if progress_cb:
                progress_cb(int(done / total * 100))
        return out

    with ThreadPoolExecutor(max_workers=pool) as ex:
        futs = [ex.submit(_one, item) for item in todo]
        for fut in as_completed(futs):
            if cancel_check and cancel_check():
                for f in futs:
                    f.cancel()
                raise TranslateCancelled("任务已取消")
            idx, text = fut.result()
            out[idx] = text
            done += 1
            if progress_cb:
                progress_cb(int(done / total * 100))
    return out


def translate_chunks(chunks: List[str], src: str, tgt: str, engine: str) -> tuple:
    """翻译多个片段并拼接。返回 (译文, 检测到的源语言|None)"""
    results = []
    detected = None
    # 多片段时并行（文本翻译长文）
    non_empty = [(i, c) for i, c in enumerate(chunks) if c.strip()]
    if len(non_empty) > 1 and _office_workers() > 1:
        texts = [c if c.strip() else "" for c in chunks]
        # 用 engine 路径：逐条仍走 _translate_one；并行仅对非空
        out_map: dict[int, tuple] = {}
        with ThreadPoolExecutor(max_workers=_office_workers()) as ex:
            futs = {
                ex.submit(_translate_one, c, src, tgt, engine): i for i, c in non_empty
            }
            for fut in as_completed(futs):
                i = futs[fut]
                out_map[i] = fut.result()
        for i, c in enumerate(chunks):
            if not c.strip():
                results.append(c)
                continue
            text, det = out_map[i]
            results.append(text)
            if detected is None and det is not None:
                detected = det
        return "\n".join(results), detected

    for chunk in chunks:
        if chunk.strip():
            text, det = _translate_one(chunk, src, tgt, engine)
            results.append(text)
            if detected is None and det is not None:
                detected = det
        else:
            results.append(chunk)
    return "\n".join(results), detected


SUPPORTED_ENGINES = ("hy_mt", "baidu")


def _translate_one(text: str, src: str, tgt: str, engine: str) -> tuple:
    """单片段翻译。返回 (译文, 检测到的源语言|None)"""
    engine = engine or os.getenv("TRANSLATE_ENGINE", "hy_mt")
    if engine == "hy_mt":
        return _hy_mt(text, src, tgt)
    if engine == "baidu":
        return _baidu(text, src, tgt)
    raise TranslateError(f"不支持的翻译引擎: {engine}")


# ──────────────────────────────────────────────────────────
#  HY-MT 本地大模型引擎
# ──────────────────────────────────────────────────────────

# 缓存模型名，避免每次翻译都查询
_hy_mt_model_cache: str = ""


def _get_hy_mt_model(base_url: str = "", api_key: str = "", timeout: int = 10) -> str:
    """从 /v1/models 获取第一个可用模型名"""
    global _hy_mt_model_cache
    if _hy_mt_model_cache:
        return _hy_mt_model_cache

    if not base_url:
        base_url = os.getenv("HY_MT_BASE_URL", "http://192.168.0.201:19891")

    extra = {}
    if api_key:
        extra["Authorization"] = f"Bearer {api_key}"

    try:
        data = _direct_get(f"{base_url}/v1/models", timeout=timeout)
        models = data.get("data", [])
        if not models:
            raise TranslateError("HY-MT 服务没有可用模型")
        _hy_mt_model_cache = models[0]["id"]
        return _hy_mt_model_cache
    except TranslateError:
        raise
    except Exception as e:
        raise TranslateError(f"获取 HY-MT 模型列表失败: {e}") from e


def _hy_mt(text: str, src: str, tgt: str) -> tuple:
    """HY-MT 本地大模型翻译，返回 (译文, 检测到的源语言|None)

    调用本地部署的 OpenAI 兼容接口（http.client 直连，不经过系统代理）：
    HY_MT_BASE_URL  默认 http://192.168.0.201:19891
    HY_MT_MODEL     默认自动从 /v1/models 获取第一个模型
    HY_MT_API_KEY   可选，默认 empty（本地部署通常不需要）
    HY_MT_TIMEOUT   单次请求超时秒数，默认 60
    """
    base_url = os.getenv("HY_MT_BASE_URL", "http://192.168.0.201:19891").rstrip("/")
    model = os.getenv("HY_MT_MODEL", "")
    api_key = os.getenv("HY_MT_API_KEY", "")
    timeout = int(os.getenv("HY_MT_TIMEOUT", "60"))

    # 自动获取模型名（仅在未配置时）
    if not model:
        model = _get_hy_mt_model(base_url, api_key, timeout)

    tgt_name = LANG_NAME_MAP.get(tgt, tgt)
    src_name = LANG_NAME_MAP.get(src, src)

    # 构造 prompt：专业翻译指令（全用英文，避免大模型对中文 system prompt 报错）
    if src == "auto":
        system_msg = (
            "You are a professional translator. "
            f"Translate the user's text into {tgt_name}. "
            "Output only the translation, no explanations or extra text. "
            "CRITICAL: Translate EVERYTHING exactly as provided, including all repeated or redundant content. "
            "Do NOT skip, summarize, merge, or compress any part of the input, even if it appears repetitive."
        )
    else:
        system_msg = (
            "You are a professional translator. "
            f"Translate the following {src_name} text into {tgt_name}. "
            "Output only the translation, no explanations or extra text. "
            "CRITICAL: Translate EVERYTHING exactly as provided, including all repeated or redundant content. "
            "Do NOT skip, summarize, merge, or compress any part of the input, even if it appears repetitive."
        )

    extra_headers = {}
    if api_key:
        extra_headers["Authorization"] = f"Bearer {api_key}"

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_msg},
            {"role": "user", "content": text},
        ],
        "temperature": 0.1,
        "max_tokens": max(len(text) * 4, 512),
    }

    try:
        data = _direct_post(
            f"{base_url}/v1/chat/completions",
            body=payload,
            extra_headers=extra_headers,
            timeout=timeout,
        )
        choices = data.get("choices", [])
        if not choices:
            raise TranslateError("HY-MT 返回结果为空")
        result = choices[0].get("message", {}).get("content", "").strip()
        # 清理模型可能输出的开头换行符（如 \n\n 前缀）
        result = result.lstrip("\n")
        if not result:
            raise TranslateError("HY-MT 翻译内容为空")
        detected = detect_language(text) if src == "auto" else None
        return result, detected
    except TranslateError:
        raise
    except ConnectionRefusedError:
        raise TranslateError(f"无法连接到 HY-MT 服务 ({base_url})，请确认服务已启动")
    except (TimeoutError, socket.timeout):
        raise TranslateError(f"HY-MT 请求超时（>{timeout}s），请检查服务状态")
    except Exception as e:
        raise TranslateError(f"HY-MT 请求失败: {e}") from e


# ──────────────────────────────────────────────────────────
#  百度翻译
#  1) API Key：大模型文本翻译 POST /ait/api/aiTextTranslate
#     Header: Authorization: Bearer <API_KEY>，body 需带 appid
#  2) APP ID + 密钥：经典签名鉴权 GET /api/trans/vip/translate
# ──────────────────────────────────────────────────────────

# 前端语言码 → 百度语言码
BAIDU_LANG_MAP = {
    "auto": "auto",
    "zh": "zh",
    "zh-TW": "cht",
    "en": "en",
    "ja": "jp",
    "ko": "kor",
    "fr": "fra",
    "de": "de",
    "es": "spa",
    "ru": "ru",
    "pt": "pt",
    "it": "it",
    "ar": "ara",
}

_BAIDU_ERROR = {
    "52001": "请求超时，请重试",
    "52002": "系统错误，请重试",
    "52003": "未授权用户，请检查 APP ID / API Key 是否正确或服务是否开通",
    "54000": "必填参数为空",
    "54001": "签名错误，请检查 APP ID / 密钥",
    "54003": "访问频率受限，请降低并发或升级套餐",
    "54004": "账户余额不足",
    "54005": "长 query 请求频繁，请降低频率",
    "58000": "客户端 IP 非法",
    "58001": "译文语言方向不支持",
    "58002": "服务当前已关闭",
    "90107": "认证未通过或未生效",
}


def _baidu_creds() -> tuple[str, str, str]:
    """返回 (appid, api_key, secret_key)。"""
    appid = (os.getenv("BAIDU_APP_ID") or "").strip()
    api_key = (os.getenv("BAIDU_API_KEY") or "").strip()
    secret = (os.getenv("BAIDU_SECRET_KEY") or "").strip()
    auth = (os.getenv("BAIDU_AUTH") or "").strip().lower()
    # 兼容：只配了 SECRET 且未强制签名时，当作 API Key（大模型鉴权）
    if not api_key and secret and auth != "sign":
        api_key = secret
    return appid, api_key, secret


def baidu_configured() -> bool:
    appid, api_key, secret = _baidu_creds()
    # API Key 模式：appid + api_key；签名模式：appid + secret
    return bool(appid and (api_key or secret))


def _baidu_parse_result(data: dict, text: str, src: str) -> tuple:
    err = data.get("error_code")
    if err not in (None, 0, "0"):
        msg = _BAIDU_ERROR.get(str(err), data.get("error_msg") or "未知错误")
        raise TranslateError(f"百度翻译错误 {err}: {msg}")

    parts = data.get("trans_result") or []
    if not parts:
        raise TranslateError("百度翻译返回结果为空")
    result = "\n".join(p.get("dst", "") for p in parts).strip()
    if not result:
        raise TranslateError("百度翻译内容为空")

    detected = None
    if src == "auto":
        from_api = (data.get("from") or "").strip()
        rev = {v: k for k, v in BAIDU_LANG_MAP.items() if k != "auto"}
        detected = rev.get(from_api) or detect_language(text)
    return result, detected


def _baidu_by_api_key(
    text: str, from_lang: str, to_lang: str, appid: str, api_key: str, timeout: int,
) -> dict:
    """大模型文本翻译：Bearer API Key + body.appid。"""
    url = (
        os.getenv("BAIDU_LLM_API_URL")
        or "https://fanyi-api.baidu.com/ait/api/aiTextTranslate"
    ).strip()
    body = {
        "appid": appid,
        "from": from_lang,
        "to": to_lang,
        "q": text,
    }
    model_type = (os.getenv("BAIDU_MODEL_TYPE") or "llm").strip()
    if model_type:
        body["model_type"] = model_type
    return _direct_post(
        url,
        body=body,
        extra_headers={"Authorization": f"Bearer {api_key}"},
        timeout=timeout,
    )


def _baidu_by_sign(
    text: str, from_lang: str, to_lang: str, appid: str, secret: str, timeout: int,
) -> dict:
    """经典通用翻译：appid + 密钥 MD5 签名。"""
    salt = str(random.randint(32768, 65536))
    sign = hashlib.md5(f"{appid}{text}{salt}{secret}".encode("utf-8")).hexdigest()
    url = (
        os.getenv("BAIDU_API_URL")
        or "https://fanyi-api.baidu.com/api/trans/vip/translate"
    ).strip()
    return _direct_get(
        url,
        params={
            "q": text,
            "from": from_lang,
            "to": to_lang,
            "appid": appid,
            "salt": salt,
            "sign": sign,
        },
        timeout=timeout,
    )


def _baidu(text: str, src: str, tgt: str) -> tuple:
    """百度翻译，返回 (译文, 检测到的源语言|None)。

    鉴权优先级：
    1. BAIDU_API_KEY（或兼容写入的 BAIDU_SECRET_KEY）+ BAIDU_APP_ID → API Key
    2. BAIDU_APP_ID + BAIDU_SECRET_KEY 且 BAIDU_AUTH=sign → 签名
    """
    appid, api_key, secret = _baidu_creds()
    auth_force = (os.getenv("BAIDU_AUTH") or "").strip().lower()  # apikey | sign | ''

    from_lang = BAIDU_LANG_MAP.get(src, src)
    to_lang = BAIDU_LANG_MAP.get(tgt, tgt)
    if to_lang == "auto":
        raise TranslateError("百度翻译目标语言不能为 auto")
    timeout = int(os.getenv("BAIDU_TIMEOUT", "30"))

    use_apikey = auth_force != "sign" and bool(appid and api_key)
    use_sign = (auth_force == "sign" or not use_apikey) and bool(appid and secret)

    if not use_apikey and not use_sign:
        raise TranslateError(
            "未配置百度翻译：请在 backend/.env 填写 "
            "BAIDU_APP_ID + BAIDU_API_KEY（推荐），或 BAIDU_APP_ID + BAIDU_SECRET_KEY"
        )

    try:
        if use_apikey:
            data = _baidu_by_api_key(text, from_lang, to_lang, appid, api_key, timeout)
        else:
            data = _baidu_by_sign(text, from_lang, to_lang, appid, secret, timeout)
    except TranslateError:
        raise
    except Exception as e:
        raise TranslateError(f"百度翻译请求失败: {e}") from e

    return _baidu_parse_result(data, text, src)


# ──────────────────────────────────────────────────────────
#  公开接口
# ──────────────────────────────────────────────────────────

def translate(text: str, src: str = "auto", tgt: str = "zh", return_detected: bool = False):
    """翻译入口，自动分块处理长文本。

    Args:
        return_detected: 为 True 时返回 (译文, 检测到的源语言) 元组，
                         为 False 时只返回译文（向后兼容）。
    """
    engine = os.getenv("TRANSLATE_ENGINE", "hy_mt")
    if not text or not text.strip():
        return ("", None) if return_detected else ""

    detected = detect_language(text) if src == "auto" else None
    # 百度单次约 6000 字节上限，按字符保守切块
    max_len = 1800 if engine == "baidu" else 4500
    chunks = chunk_text(text, max_len=max_len)
    result, chunk_detected = translate_chunks(chunks, src, tgt, engine)
    if detected is None:
        detected = chunk_detected
    return (result, detected) if return_detected else result
