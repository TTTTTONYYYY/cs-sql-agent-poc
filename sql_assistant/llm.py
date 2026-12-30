"""Lightweight Chat Completions client with JSON-mode fallback, retries, and resilient JSON parser."""
import http.client
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_TRANSIENT_HTTP_CODES = {429, 500, 502, 503, 504}
_LAST_META = threading.local()
_JSON_UNSUPPORTED_LOCK = threading.Lock()
_JSON_MODE_UNSUPPORTED = set()


def clear_last_call_meta():
    """Clear thread-local metadata recorded by the last complete_with_meta call."""
    _LAST_META.value = None


def get_last_call_meta():
    """Return a copy of metadata from the last complete_with_meta call on this thread."""
    meta = getattr(_LAST_META, "value", None)
    return dict(meta) if isinstance(meta, dict) else {}


def load_dotenv(env_path=None):
    """Load key=value pairs from .env without overriding existing environment variables."""
    target = Path(env_path) if env_path else ROOT / ".env"
    if not target.is_file():
        return
    for raw_line in target.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def _env_int(name, default):
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return max(0, int(str(raw).strip()))
    except ValueError:
        return default


def _env_float(name, default):
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return max(1.0, float(str(raw).strip()))
    except ValueError:
        return default


def _read_http_detail(error):
    try:
        return error.read().decode("utf-8", errors="replace").strip()[:300]
    except Exception:
        return ""


def _mentions_json_mode(detail):
    lowered = (detail or "").lower()
    return "response_format" in lowered or "json_object" in lowered


def _parse_usage(data):
    raw = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    prompt_tokens = int(raw.get("prompt_tokens") or 0)
    completion_tokens = int(raw.get("completion_tokens") or 0)
    total_tokens = int(raw.get("total_tokens") or (prompt_tokens + completion_tokens))
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
    }


def complete_with_meta(
    messages,
    *,
    json_mode=None,
    tools=None,
    tool_choice=None,
    max_retries=None,
    timeout=None,
    urlopen_fn=None,
    sleep_fn=None,
):
    """Call an OpenAI-compatible Chat Completions endpoint with retries and usage telemetry."""
    load_dotenv()
    required = ("MODEL_BASE_URL", "MODEL_NAME", "MODEL_API_KEY")
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        raise ValueError("缺少模型配置 " + ", ".join(missing) + "。请按 README 配置 .env 或环境变量后重试。")

    base_url = os.environ["MODEL_BASE_URL"].rstrip("/")
    model_name = os.environ["MODEL_NAME"]
    api_key = os.environ["MODEL_API_KEY"]

    if tools:
        use_json_mode = False
    elif json_mode is None:
        use_json_mode = os.environ.get("MODEL_JSON_MODE", "1").strip() != "0"
    else:
        use_json_mode = bool(json_mode)

    retries_limit = _env_int("MODEL_MAX_RETRIES", 3) if max_retries is None else max(0, int(max_retries))
    req_timeout = _env_float("MODEL_TIMEOUT_SECONDS", 60.0) if timeout is None else float(timeout)
    opener = urlopen_fn or urllib.request.urlopen
    sleeper = sleep_fn or time.sleep

    endpoint_key = (base_url, model_name)
    with _JSON_UNSUPPORTED_LOCK:
        if endpoint_key in _JSON_MODE_UNSUPPORTED:
            use_json_mode = False

    started = time.monotonic()
    attempt = 0
    retries_used = 0
    json_fallback_attempted = False

    while True:
        payload = {"model": model_name, "messages": messages}
        if os.environ.get("MODEL_OMIT_TEMPERATURE") != "1":
            payload["temperature"] = 0
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice if tool_choice is not None else "auto"
        elif use_json_mode:
            payload["response_format"] = {"type": "json_object"}
        body = json.dumps(payload).encode("utf-8")

        request = urllib.request.Request(
            base_url + "/chat/completions",
            body,
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + api_key,
            },
        )
        try:
            with opener(request, timeout=req_timeout) as response:
                data = json.load(response)
            break
        except urllib.error.HTTPError as error:
            detail = _read_http_detail(error)
            if (
                error.code == 400
                and use_json_mode
                and not json_fallback_attempted
                and _mentions_json_mode(detail)
            ):
                use_json_mode = False
                json_fallback_attempted = True
                with _JSON_UNSUPPORTED_LOCK:
                    _JSON_MODE_UNSUPPORTED.add(endpoint_key)
                continue
            if error.code in _TRANSIENT_HTTP_CODES and attempt < retries_limit:
                sleeper(0.5 * (2**attempt))
                attempt += 1
                retries_used += 1
                continue
            message = f"模型接口返回 HTTP {error.code}"
            if detail:
                message += f"：{detail}"
            raise ValueError(message) from error
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, socket.timeout, OSError) as error:
            if attempt < retries_limit:
                sleeper(0.5 * (2**attempt))
                attempt += 1
                retries_used += 1
                continue
            reason = getattr(error, "reason", None) or str(error)
            raise ValueError(f"无法连接模型服务：{reason}") from error

    try:
        message = data["choices"][0]["message"]
        if not isinstance(message, dict):
            raise TypeError("message must be a dict")
        raw_content = message.get("content")
        raw_tool_calls = message.get("tool_calls")
    except (KeyError, IndexError, TypeError) as error:
        raise ValueError("模型服务返回格式异常。") from error

    content = raw_content if isinstance(raw_content, str) else ""
    tool_calls = raw_tool_calls if isinstance(raw_tool_calls, list) else []
    if not content.strip() and not tool_calls:
        raise ValueError("模型服务未返回有效文本。")

    latency_ms = int(round((time.monotonic() - started) * 1000))
    usage = _parse_usage(data)
    meta = {
        "model": model_name,
        "latency_ms": latency_ms,
        "retries": retries_used,
        "usage": usage,
        "prompt_tokens": usage["prompt_tokens"],
        "completion_tokens": usage["completion_tokens"],
        "total_tokens": usage["total_tokens"],
    }
    _LAST_META.value = meta
    return {
        "content": content,
        "tool_calls": tool_calls,
        "message": message,
        **meta,
    }


def complete(messages):
    """Call an OpenAI-compatible Chat Completions endpoint and return assistant text."""
    return complete_with_meta(messages)["content"]


def complete_turn(messages, *, tools=None, tool_choice=None, json_mode=None):
    """Call an OpenAI-compatible endpoint and return full content, tool_calls, and usage metadata."""
    return complete_with_meta(
        messages,
        tools=tools,
        tool_choice=tool_choice,
        json_mode=json_mode,
    )


def parse_json_object(content):
    """Parse a JSON object from model output, tolerating Markdown fences or wrapper prose."""
    text = (content or "").strip()
    fence_match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, flags=re.IGNORECASE | re.DOTALL)
    if fence_match:
        text = fence_match.group(1).strip()

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("模型输出不是合法的 JSON 对象")
        try:
            parsed = json.loads(text[start : end + 1])
        except json.JSONDecodeError as error:
            raise ValueError(f"模型输出 JSON 解析失败：{error}") from error

    if not isinstance(parsed, dict):
        raise ValueError("模型输出不是合法的 JSON 对象")
    return parsed
