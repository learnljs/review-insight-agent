"""模型配置：网页上改、只存本机、环境变量优先。

为什么要有这一层（`方案说明.md` 第七节「密钥不进代码」的落地）：
- 交作业/答辩时不可能让评委去设环境变量，所以配置入口放到页面上；
- 但密钥不能进 git：配置写到 `outputs/large/query/model_config.json`（运行时目录，
  已在 .gitignore 里），文件尽量按 0600 落盘；读取时也绝不把整把 key 回传页面，
  只回 `has_key` 与 `key_masked`；
- trace 与日志里只记模型名，不记 key（`llm_answer` 那边也是同一口径）。

优先级（从高到低）——环境变量 > 本机配置文件 > 未配置：
1. 环境变量 `LLM_API_KEY` / `OPENAI_API_KEY` 存在：视为「部署方指定」，页面只读展示，
   避免页面上填的 key 悄悄盖掉 CI 里配的那把；
2. 配置文件里 `enabled=True` 且 key 非空：用文件里的；
3. 其余情况：不启用模型作答，问答走模板版（护栏与证据链完全不受影响）。

配置项：`enabled`（开关）、`base_url`（OpenAI 兼容根地址）、`model`（模型名）、
`api_key`、`updated_at`（最后修改时间，页面用来提示「已保存」）。
"""

import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from src.agent.llm_answer import DEFAULT_BASE_URL, LLMAnswerer

ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = Path(os.environ.get("MODEL_CONFIG_PATH")
                   or (ROOT / "outputs" / "large" / "query" / "model_config.json"))

# 所有读写串行化：页面保存与并发问答同时发生时，不让读到写一半的文件
_LOCK = threading.RLock()


def _default() -> dict:
    return {"enabled": False, "base_url": DEFAULT_BASE_URL, "model": "",
            "api_key": "", "updated_at": None}


def _path(path: Path | str | None = None) -> Path:
    return Path(path) if path else CONFIG_PATH


def load_config(path: Path | str | None = None) -> dict:
    """读配置；文件不存在 / 损坏都返回默认值，不让页面因为一个坏 JSON 打不开。"""
    p = _path(path)
    cfg = _default()
    with _LOCK:
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return cfg
    if not isinstance(raw, dict):
        return cfg
    cfg["enabled"] = bool(raw.get("enabled"))
    cfg["base_url"] = str(raw.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
    cfg["model"] = str(raw.get("model") or "")
    cfg["api_key"] = str(raw.get("api_key") or "")
    cfg["updated_at"] = raw.get("updated_at") or None
    return cfg


def clean_base_url(value: str) -> str:
    """校验并规整接口地址：只接受 http/https，去掉结尾斜杠。"""
    url = (value or "").strip().rstrip("/")
    if not url:
        return DEFAULT_BASE_URL
    if not (url.startswith("http://") or url.startswith("https://")):
        raise ValueError("接口地址必须以 http:// 或 https:// 开头")
    if len(url) > 300:
        raise ValueError("接口地址过长")
    return url


def save_config(patch: dict, path: Path | str | None = None) -> dict:
    """合并保存。约定：

    - `api_key` 缺省或空串：保留原 key（页面上「留空表示不修改」）；
    - `clear_key=True`：显式清空（页面上「删除已保存的 Key」）；
    - 其余字段按传入值覆盖，非法值抛 ValueError 给接口层回 400。
    """
    if not isinstance(patch, dict):
        raise ValueError("配置必须是对象")
    p = _path(path)
    with _LOCK:
        cfg = load_config(p)
        if "enabled" in patch:
            cfg["enabled"] = bool(patch.get("enabled"))
        if "base_url" in patch:
            cfg["base_url"] = clean_base_url(str(patch.get("base_url") or ""))
        if "model" in patch:
            model = str(patch.get("model") or "").strip()
            if len(model) > 100:
                raise ValueError("模型名过长")
            cfg["model"] = model
        if patch.get("clear_key"):
            cfg["api_key"] = ""
        else:
            key = str(patch.get("api_key") or "").strip()
            if key:
                if len(key) > 400:
                    raise ValueError("API Key 过长")
                cfg["api_key"] = key
        cfg["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")

        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)          # 原子替换，避免并发下读到半个文件
        try:
            os.chmod(p, 0o600)      # POSIX 上限制为本人可读写；Windows 上是尽力而为
        except OSError:
            pass
        return cfg


def mask_key(key: str) -> str:
    """只露头尾，够用户认「是不是这把」，又不至于泄露。"""
    key = key or ""
    if not key:
        return ""
    if len(key) <= 8:
        return "＊" * len(key)
    return f"{key[:3]}…{key[-4:]}（共 {len(key)} 位）"


def env_config() -> dict | None:
    """部署方通过环境变量指定的配置；没有 key 就返回 None。"""
    key = os.environ.get("LLM_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
    if not key:
        return None
    return {
        "api_key": key,
        "base_url": (os.environ.get("LLM_BASE_URL") or os.environ.get("OPENAI_BASE_URL")
                     or DEFAULT_BASE_URL).rstrip("/"),
        "model": os.environ.get("LLM_MODEL") or "",
    }


def effective(path: Path | str | None = None) -> dict:
    """最终生效的配置：`{source, enabled, base_url, model, api_key}`。

    source 三值：`env`（环境变量）/ `file`（页面保存）/ `none`（未配置）。
    """
    env = env_config()
    if env:
        return {"source": "env", **env, "enabled": True}
    cfg = load_config(path)
    if cfg["enabled"] and cfg["api_key"] and cfg["model"]:
        return {"source": "file", "enabled": True, "base_url": cfg["base_url"],
                "model": cfg["model"], "api_key": cfg["api_key"]}
    return {"source": "none", "enabled": False, "base_url": cfg["base_url"],
            "model": cfg["model"], "api_key": ""}


def public_view(path: Path | str | None = None) -> dict:
    """给页面看的配置：**不含完整 key**，只有 has_key 与掩码。"""
    cfg = load_config(path)
    eff = effective(path)
    env = env_config()
    reasons = {
        "env": "环境变量已指定（页面只读）",
        "file": "已启用，模型写在页面配置里",
        "none": _none_reason(cfg, env),
    }
    return {
        "enabled": bool(eff["enabled"]),
        "source": eff["source"],
        "base_url": eff["base_url"],
        "model": eff["model"],
        "has_key": bool(eff["api_key"]),
        "key_masked": mask_key(eff["api_key"]),
        "saved_key_masked": mask_key(cfg["api_key"]),
        "editable": env is None,          # 环境变量优先时不让页面改，避免「改了不生效」
        "updated_at": cfg["updated_at"],
        "state": reasons[eff["source"]],
        "file": str(_path(path)),
    }


def _none_reason(cfg: dict, env: dict | None) -> str:
    if env:
        return "环境变量已指定（页面只读）"
    if not cfg["enabled"]:
        return "模型作答已关闭，问答走模板版"
    if not cfg["api_key"]:
        return "已开启但缺少 API Key"
    if not cfg["model"]:
        return "已开启但缺少模型名"
    return "未配置"


def runtime_answerer(mode: str = "auto", path: Path | str | None = None,
                     timeout: float = 30):
    """按当前配置构造作答器。返回 None 表示这次就用模板版（不是失败，是设定）。

    `template` 模式（命令行 `--answerer template` / 环境 `ANSWER_MODE=template`）
    强制模板，页面配置也不生效，用于离线答辩与对照。
    """
    mode = (mode or "auto").strip().lower()
    if mode in ("template", "rule", "off", "none"):
        return None
    if (os.environ.get("ANSWER_MODE") or "").strip().lower() in ("template", "rule", "off"):
        return None
    eff = effective(path)
    if not eff["enabled"] or not eff["api_key"] or not eff["model"]:
        return None
    return LLMAnswerer(model=eff["model"], base_url=eff["base_url"],
                       api_key=eff["api_key"], timeout=timeout)


def probe(base_url: str, model: str, api_key: str, timeout: float = 15) -> dict:
    """用一次极小的请求验证「地址 + 模型 + key」能不能通，不产生实质内容。

    只回 ok / 延迟 / 错误摘要，错误里不带 key（HTTPError 的 body 也不回传）。
    """
    base = clean_base_url(base_url)
    if not model:
        return {"ok": False, "error": "模型名为空"}
    if not api_key:
        return {"ok": False, "error": "API Key 为空"}
    payload = {"model": model, "temperature": 0,
               "max_tokens": 4,
               "messages": [{"role": "user", "content": "ping"}]}
    req = urllib.request.Request(
        f"{base}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        hint = {401: "Key 无效或无权限", 403: "Key 无权限", 404: "接口地址或模型名不对",
                429: "触发限流或额度不足"}.get(e.code, "接口返回错误")
        return {"ok": False, "error": f"HTTP {e.code}（{hint}）",
                "latency_ms": int((time.perf_counter() - t0) * 1000)}
    except urllib.error.URLError as e:
        return {"ok": False, "error": f"连不上：{getattr(e, 'reason', e)}",
                "latency_ms": int((time.perf_counter() - t0) * 1000)}
    except TimeoutError:
        return {"ok": False, "error": f"超时（>{timeout}s）",
                "latency_ms": int((time.perf_counter() - t0) * 1000)}

    latency = int((time.perf_counter() - t0) * 1000)
    try:
        data = json.loads(raw)
        content = data["choices"][0]["message"].get("content") or ""
    except (json.JSONDecodeError, KeyError, IndexError, TypeError, AttributeError):
        return {"ok": False, "error": "返回不是可用的 chat completion", "latency_ms": latency}
    return {"ok": True, "latency_ms": latency,
            "reply": (content or "").strip()[:40]}
