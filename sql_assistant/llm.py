"""Lightweight Chat Completions client and resilient JSON parser."""
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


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


def complete(messages):
    """Call an OpenAI-compatible Chat Completions endpoint and return assistant text."""
    load_dotenv()
    required = ("MODEL_BASE_URL", "MODEL_NAME", "MODEL_API_KEY")
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        raise ValueError("缺少模型配置 " + ", ".join(missing) + "。请按 README 配置 .env 或环境变量后重试。")

    payload = {"model": os.environ["MODEL_NAME"], "messages": messages}
    if os.environ.get("MODEL_OMIT_TEMPERATURE") != "1":
        payload["temperature"] = 0
    body = json.dumps(payload).encode("utf-8")

    request = urllib.request.Request(
        os.environ["MODEL_BASE_URL"].rstrip("/") + "/chat/completions",
        body,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + os.environ["MODEL_API_KEY"],
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            data = json.load(response)
    except urllib.error.HTTPError as error:
        detail = ""
        try:
            detail = error.read().decode("utf-8", errors="replace").strip()[:300]
        except OSError:
            detail = ""
        message = f"模型接口返回 HTTP {error.code}"
        if detail:
            message += f"：{detail}"
        raise ValueError(message) from error
    except urllib.error.URLError as error:
        raise ValueError(f"无法连接模型服务：{error.reason}") from error

    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as error:
        raise ValueError("模型服务返回格式异常。") from error
    if not isinstance(content, str) or not content.strip():
        raise ValueError("模型服务未返回有效文本。")
    return content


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
