"""作答缓存：同一台机器、同一份材料，重问一次不再花第二次钱。

为什么值得做（而不是「让模板缓存答案」）：
- 模型作答是这套链路里唯一有延迟、有成本的一步，演示时同一句问题会被点很多遍；
- 缓存键是 `问题 + 身份 + 模型 + 指标行 + 证据编号 + 是否降级` 的哈希 —— 材料一变
  （数据更新、检索结果不同）键就变，不会拿旧材料的话去解释新数字；
- 命中后仍然要过一遍 `validate_narrative`：历史缓存若因数据更新而失配，就地作废、
  重新问模型，不会把过期结论端给用户。

存储：`outputs/large/query/answer_cache.json`（本机运行时目录，不进 git）。
只在**模型作答成功且校验通过**之后写入；模板版不写缓存（本来就是确定的）。
"""

import hashlib
import json
import os
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CACHE_PATH = Path(os.environ.get("ANSWER_CACHE_PATH")
                  or (ROOT / "outputs" / "large" / "query" / "answer_cache.json"))
MAX_ENTRIES = 300


class AnswerCache:
    """小容量 LRU：按写入时间淘汰，够演示与本机反复问，不无上限长胖。"""

    def __init__(self, path: Path | str | None = None, max_entries: int = MAX_ENTRIES):
        self.path = Path(path) if path else CACHE_PATH
        self.max_entries = max_entries
        self._lock = threading.RLock()
        self._entries: dict | None = None

    # ---- 键 ---------------------------------------------------------------
    @staticmethod
    def make_key(question: str, role: str | None, model: str,
                 metric_text: str, evidence_ids: list, degraded: bool) -> str:
        """材料指纹。任何一个字段变了，就是另一次提问，不该命中旧答案。"""
        blob = json.dumps({"q": question, "role": role, "model": model,
                           "m": metric_text, "ids": list(evidence_ids or []),
                           "d": bool(degraded)}, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]

    # ---- 读写 -------------------------------------------------------------
    def get(self, key: str) -> str | None:
        with self._lock:
            item = self._load().get(key)
        if not isinstance(item, dict):
            return None
        text = item.get("narrative")
        return text if isinstance(text, str) and text.strip() else None

    def put(self, key: str, narrative: str, question: str = "", model: str = "") -> None:
        if not (narrative or "").strip():
            return
        with self._lock:
            entries = self._load()
            entries[key] = {"narrative": narrative, "question": question[:80],
                            "model": model, "created_at": time.time()}
            if len(entries) > self.max_entries:
                ordered = sorted(entries.items(), key=lambda kv: kv[1].get("created_at", 0))
                entries = dict(ordered[-self.max_entries:])
            self._entries = entries
            self._flush(entries)

    def drop(self, key: str) -> None:
        with self._lock:
            entries = self._load()
            if key in entries:
                entries.pop(key)
                self._entries = entries
                self._flush(entries)

    def stats(self) -> dict:
        with self._lock:
            entries = self._load()
        return {"size": len(entries), "max": self.max_entries, "path": str(self.path)}

    def clear(self) -> int:
        with self._lock:
            n = len(self._load())
            self._entries = {}
            self._flush({})
        return n

    # ---- 内部 -------------------------------------------------------------
    def _load(self) -> dict:
        if self._entries is not None:
            return self._entries
        entries = {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("entries"), dict):
                entries = {k: v for k, v in raw["entries"].items() if isinstance(v, dict)}
        except (OSError, json.JSONDecodeError):
            entries = {}      # 坏了就当空缓存：缓存永远不该阻塞问答
        self._entries = entries
        return entries

    def _flush(self, entries: dict) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(json.dumps({"entries": entries}, ensure_ascii=False),
                           encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass              # 写不进去也不影响本次回答，只是下次不命中


# 服务与命令行共用一个实例；测试里传自己的临时路径，别碰真实缓存
DEFAULT_CACHE = AnswerCache()
