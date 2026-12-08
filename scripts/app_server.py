"""页面后端：标准库 HTTP 服务，给前端供数 + 转问答。

设计红线（方案说明第七节）：
- 图表与问答读同一批指标表 / 索引库，取数一律走 W3 三个工具函数，不另写 SQL 口径。
- 数字原样返回，不做格式化、不外推； QueryMetricsError 等参数错误直接回 400。
- 只监听 127.0.0.1，不对外暴露。

接口：
  GET  /api/categories              -> 品类病历卡（差评率排序 + 最差方面）
  GET  /api/aspects?cat_l1=...      -> 单品类 8 个方面体检
  GET  /api/negatives?cat_l1=...&aspect=...  -> 差评原话 + source_id
  GET  /api/top-products?cat_l1=... -> 该品类商品可信榜
  GET  /api/evidence?source_id=... -> 按编号实时取回评论原文
  GET  /api/profile              -> 顾客画像指标（实时读指标库）
  GET  /api/insight              -> 关键洞察指标（实时读指标库）
  GET  /api/model-config         -> 模型作答状态（不含完整 Key，只回掩码）
  POST /api/ask  {"question": "..."} -> run_agent 回答 + trace 证据
  POST /api/model-config         -> 保存页面上的模型配置并把作答器热切换
  POST /api/model-config/test    -> 用一次极小请求测试「地址 + 模型 + Key」
  POST /api/model-config/cache   -> 清空本机作答缓存

运行：python scripts/app_server.py [--port 8765] [--cors-origin http://127.0.0.1:3000]

安全：只监听 127.0.0.1；静态文件按 web/ 真实目录边界校验，越界（../ 逃逸、
      web-evil 这类同前缀兄弟目录）一律 404；CORS 默认不发，需要跨端口调试
      时用 --cors-origin 显式指定单个来源。
"""

import argparse
import json
import os
import sqlite3
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.tools.query_metrics import query_metrics, QueryMetricsError
from src.tools.search_reviews import search_reviews, SearchReviewsError, ALLOWED_ASPECTS
from src.tools.get_evidence import get_evidence, GetEvidenceError
from src.agent.run_agent import run_agent, VALID_ROLES
from src.agent import model_config
from src.agent.answer_cache import DEFAULT_CACHE as ANSWER_CACHE
from scripts.build_insight_data import build_payload as build_insight_payload

STATIC = REPO / "web"
DB = REPO / "outputs" / "large" / "query" / "metrics.db"
INDEX = REPO / "outputs" / "large" / "query" / "review_index.db"
INSIGHT_CACHE_FILE = REPO / "outputs" / "large" / "query" / "insight_cache.json"
_EVIDENCE_COUNT = None
_EVIDENCE_COUNT_LOCK = threading.Lock()
_INSIGHT_LOCK = threading.Lock()
_INSIGHT_CACHE = {"stamp": None, "payload": None}
# 跨源调试时才发 CORS 头；默认关闭（页面与接口同源，不需要 *）
_CORS_ORIGIN = None
# T23 作答器：默认 auto（页面配置或环境变量就绪时模型写解读，失败自动回落模板）。
# T24 起配置改为页面可改（/api/model-config），存在本机 outputs/large/query/model_config.json；
# --answerer template 或 ANSWER_MODE=template 可强制模板版，用于对比与离线答辩环境。
_ANSWERER = None
_ANSWERER_MODE = "auto"
_ANSWERER_LOCK = threading.RLock()


def rebuild_answerer(mode: str | None = None):
    """按当前生效配置重建作答器；页面保存配置后立即调用，不需要重启服务。"""
    global _ANSWERER, _ANSWERER_MODE
    with _ANSWERER_LOCK:
        if mode is not None:
            _ANSWERER_MODE = mode
        _ANSWERER = model_config.runtime_answerer(_ANSWERER_MODE)
        return _ANSWERER


def answerer_state():
    """给接口与启动日志共用的一行状态：谁在写解读。"""
    view = model_config.public_view()
    view["ok"] = True
    view["mode"] = _ANSWERER_MODE
    view["active"] = _ANSWERER is not None
    view["cache"] = ANSWER_CACHE.stats()
    # --answerer template 或 ANSWER_MODE=template 时页面配置不生效，明确告诉前端别让用户白填
    forced = _ANSWERER_MODE in ("template", "rule", "off", "none") or (
        os.environ.get("ANSWER_MODE") or "").strip().lower() in ("template", "rule", "off")
    view["locked"] = forced
    if forced:
        view["editable"] = False
        view["state"] = "服务以模板模式启动（--answerer template），页面配置不生效"
    return view


def save_model_config(patch: dict) -> dict:
    """保存页面配置并热更新作答器；非法值抛 ValueError 由接口层回 400。"""
    model_config.save_config(patch)
    rebuild_answerer()
    return answerer_state()


def test_model_config(patch: dict) -> dict:
    """测试连接：页面上填了就用填的，没填 key 就用已保存的。"""
    saved = model_config.load_config()
    eff = model_config.effective()
    base_url = patch.get("base_url") or eff.get("base_url") or saved["base_url"]
    model = (patch.get("model") or "").strip() or eff.get("model") or saved["model"]
    api_key = (patch.get("api_key") or "").strip() or eff.get("api_key") or saved["api_key"]
    out = model_config.probe(base_url, model, api_key)
    out["ok"] = bool(out.get("ok"))
    return out


def clear_answer_cache() -> dict:
    n = ANSWER_CACHE.clear()
    return {"ok": True, "cleared": n, "cache": ANSWER_CACHE.stats()}

# 画像快照里的展示字段（sample_title）：按 mtime 缓存，别每次请求都读一遍磁盘
_PROFILE_TITLES = {"mtime": None, "data": {}, "reads": 0, "hits": 0}
_PROFILE_TITLES_LOCK = threading.Lock()


def set_cors_origin(origin):
    """--cors-origin 传入才发 Access-Control-Allow-Origin；空串/None 表示关闭。"""
    global _CORS_ORIGIN
    _CORS_ORIGIN = (origin or "").strip() or None


def _rate(negative, positive):
    denom = (negative or 0) + (positive or 0)
    return round(negative / denom, 4) if denom else None


def evidence_count():
    """全局 KPI 用：评论库里可回查的证据总数，只数一次后缓存。

    加锁是必需的：启动预热线程和首批请求会同时进来，没有锁就会对着 406 万行
    各数一遍（2026-12-05 实测：无锁首调 6.5 秒，加锁后预热一次、请求复用）。
    """
    global _EVIDENCE_COUNT
    if _EVIDENCE_COUNT is None:
        with _EVIDENCE_COUNT_LOCK:
            if _EVIDENCE_COUNT is None:
                conn = sqlite3.connect(str(INDEX))
                try:
                    _EVIDENCE_COUNT = conn.execute(
                        "SELECT COUNT(*) FROM reviews").fetchone()[0]
                finally:
                    conn.close()
    return _EVIDENCE_COUNT


def categories_payload():
    """品类病历卡：差评率主排序，附最差方面与差评绝对数。"""
    cat = query_metrics("category_l1_metrics", order_by="negative", desc=True,
                        limit=100)["rows"]
    asp = query_metrics("aspect_l1_metrics", order_by="negative_rate", desc=True,
                        limit=100)["rows"]
    worst = {}
    for r in asp:
        if r.get("negative_rate") is None or not r.get("confident"):
            continue
        cur = worst.get(r["cat_l1"])
        if cur is None or r["negative_rate"] > cur["negative_rate"]:
            worst[r["cat_l1"]] = {
                "aspect": r["aspect"], "negative_rate": r["negative_rate"],
                "mentions": r["mentions"],
            }
    out = []
    for r in cat:
        if not r.get("confident"):
            continue
        denom = (r["positive"] or 0) + (r["negative"] or 0)
        out.append({
            "cat_l1": r["cat_l1"], "total": r["total"],
            "positive": r["positive"], "negative": r["negative"],
            "neutral": r["neutral"], "with_comment": r["with_comment"],
            "positive_rate": r["positive_rate"],
            "negative_rate": _rate(r["negative"], r["positive"]),
            # T11：区间直接读指标表（wilson_lower/upper 是好评率区间），
            # 页面按镜像换算是「差评率区间」，不再在前端算 Wilson
            "wilson_lower": r.get("wilson_lower"),
            "wilson_upper": r.get("wilson_upper"),
            "worst_aspect": worst.get(r["cat_l1"]),
        })
    # 主排序用差评率（好评率在 87%-92% 贴天花板，不可分）
    out.sort(key=lambda x: (x["negative_rate"] is None,
                            -(x["negative_rate"] or 0), -x["negative"]))
    return {"ok": True, "categories": out, "evidence_count": evidence_count(),
            "source": "category_l1_metrics + aspect_l1_metrics + review_index.db"}


def aspects_payload(cat_l1):
    rows = query_metrics("aspect_l1_metrics", dimension="cat_l1", value=cat_l1,
                         order_by="negative_rate", desc=True, limit=100)["rows"]
    out = [{
        "aspect": r["aspect"], "mentions": r["mentions"],
        "positive": r["positive"], "negative": r["negative"],
        "positive_rate": r["positive_rate"], "negative_rate": r["negative_rate"],
        "wilson_lower": r.get("wilson_lower"), "wilson_upper": r.get("wilson_upper"),
        "confident": bool(r["confident"]),
    } for r in rows]
    return {"ok": True, "cat_l1": cat_l1, "aspects": out,
            "source": "aspect_l1_metrics"}


def negatives_payload(cat_l1, aspect, limit):
    # 方面白名单只在工具层维护一份（与指标表 aspect_l1_metrics 同一套名称），
    # 服务层不再手抄：手抄的那份漏改时，非法方面会一路查到检索层。
    if not aspect or aspect not in ALLOWED_ASPECTS:
        raise QueryMetricsError(
            f"aspect 不在词典白名单：{'、'.join(sorted(ALLOWED_ASPECTS))}")
    # 态度过滤放检索层（契约第三节）：索引里全量入库，这里按 label=0 取差评
    res = search_reviews(query=aspect, top_k=min(max(limit, 1), 20),
                         aspect=aspect, label=0, cat_l1=cat_l1)
    return {"ok": True, "cat_l1": cat_l1, "aspect": aspect,
            "found": res["found"], "no_evidence": res["no_evidence"],
            "reviews": res["reviews"], "source": "review_index.db (FTS5, label=0)"}


def top_products_payload(cat_l1, limit):
    # 未选类目时不做维度过滤，直接取全库可信榜；否则按 cat_l1 过滤。
    kwargs = ({"dimension": "cat_l1", "value": cat_l1} if cat_l1 else {})
    rows = query_metrics(
        "product_rank_metrics",
        order_by="rank_score", desc=True, limit=min(max(limit, 1), 100),
        **kwargs,
    )["rows"]
    return {"ok": True, "cat_l1": cat_l1, "products": rows,
            "source": "product_rank_metrics (Wilson 95% 下界)"}


def evidence_payload(source_id):
    """按编号取原文，页面证据抽屉与 Agent 共用 get_evidence 工具。"""
    res = get_evidence([source_id])
    items = res.get("evidence") or []
    return {"ok": True, "evidence": items[0] if items else None,
            "missing": res.get("missing", [])}


def _sample_titles():
    """评论标题是离线补到画像快照里的展示字段；指标表本身没有昵称。

    首次读盘后按 mtime 缓存：文件不变就复用，连点画像页不会反复解析同一个 JSON。
    """
    path = STATIC / "profile-data.json"
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        return {}
    cache = _PROFILE_TITLES
    if cache["mtime"] == mtime:
        cache["hits"] += 1
        return cache["data"]
    with _PROFILE_TITLES_LOCK:
        if cache["mtime"] == mtime:   # 并发下第二个线程直接复用
            cache["hits"] += 1
            return cache["data"]
        data = json.loads(path.read_text(encoding="utf-8"))
        out = {}
        for group in data.get("typical_users", {}).values():
            for u in group:
                out[int(u["userId"])] = u.get("sample_title", "")
        cache.update(mtime=mtime, data=out)
        cache["reads"] += 1
    return out


def profile_payload():
    """顾客画像：用户分层、品类占比、星级分布、典型用户，全部实时读指标库。"""
    titles = _sample_titles()
    conn = sqlite3.connect(str(DB))
    conn.row_factory = sqlite3.Row
    try:
        frequency = [dict(r) for r in conn.execute(
            "SELECT frequency_band,users,reviews,user_pct,review_pct "
            "FROM user_frequency_metrics ORDER BY users"
        )]
        loyalty = [dict(r) for r in conn.execute(
            "SELECT metric,value FROM user_loyalty_metrics"
        )]
        rating_dist = [{
            "rating": int(r["rating"]), "count": r["count"], "pct": r["pct"]
        } for r in conn.execute(
            "SELECT rating,count,pct FROM rating_distribution ORDER BY rating"
        )]
        total = conn.execute(
            "SELECT COALESCE(SUM(total),0) FROM category_l1_metrics"
        ).fetchone()[0] or 1
        category_share = [{
            "cat_l1": r["cat_l1"], "total": r["total"],
            "share": round(r["total"] / total, 6)
        } for r in conn.execute(
            "SELECT cat_l1,total FROM category_l1_metrics ORDER BY total DESC"
        )]

        def users(sql):
            return [{
                **dict(r), "sample_title": titles.get(int(r["userId"]), "")
            } for r in conn.execute(sql)]

        typical = {
            "most_reviews": users(
                "SELECT userId,reviews,avg_rating,neg_rate,top_cat,top_cat_n,n_cats "
                "FROM user_profile_metrics WHERE reviews>=10 "
                "ORDER BY reviews DESC LIMIT 8"
            ),
            "most_categories": users(
                "SELECT userId,reviews,avg_rating,neg_rate,top_cat,top_cat_n,n_cats "
                "FROM user_profile_metrics WHERE reviews>=10 "
                "ORDER BY n_cats DESC,reviews DESC LIMIT 6"
            ),
        }
        mapped = conn.execute(
            "SELECT COALESCE(SUM(reviews),0) FROM user_profile_metrics"
        ).fetchone()[0]
        # 数据集说明卡（页面「这批数据是什么」）：规模数字一律现算，
        # 不在页面源码里写死，受 check_page_literals.py 约束。
        ds = conn.execute(
            "SELECT (SELECT COALESCE(SUM(total),0) FROM category_l1_metrics),"
            " (SELECT COALESCE(SUM(with_comment),0) FROM category_l1_metrics),"
            " (SELECT COUNT(*) FROM product_metrics),"
            " (SELECT COUNT(*) FROM category_l1_metrics),"
            " (SELECT COUNT(*) FROM category_l3_metrics),"
            " (SELECT COALESCE(SUM(users),0) FROM user_frequency_metrics),"
            " (SELECT MIN(year) FROM year_metrics),"
            " (SELECT MAX(year) FROM year_metrics)"
        ).fetchone()
        dataset = {
            "ratings": int(ds[0] or 0),
            "with_comment": int(ds[1] or 0),
            "products": int(ds[2] or 0),
            "cat_l1": int(ds[3] or 0),
            "cat_l3": int(ds[4] or 0),
            "users": int(ds[5] or 0),
            "year_min": int(ds[6]) if ds[6] is not None else None,
            "year_max": int(ds[7]) if ds[7] is not None else None,
        }
        return {
            "ok": True,
            "frequency": frequency,
            "loyalty": loyalty,
            "rating_dist": rating_dist,
            "category_share": category_share,
            "typical_users": typical,
            "mapped_reviews": mapped,
            "dataset": dataset,
            "source": "metrics.db 扩展指标表（实时读取）",
        }
    finally:
        conn.close()


def _insight_stamp():
    """指标库、评论库与取数脚本的更新时间；都不变才用缓存，避免每次重算。
    取数脚本纳入戳：改了 build_insight_data.py 的口径/字段后缓存自动失效，
    不会把旧结构（缺新字段）继续喂给页面。"""
    parts = []
    for p in (DB, INDEX, REPO / "scripts" / "build_insight_data.py"):
        try:
            parts.append(str(int(p.stat().st_mtime)))
        except OSError:
            parts.append("0")
    return "|".join(parts)


def _load_cached_insight(stamp):
    if _INSIGHT_CACHE["stamp"] == stamp and _INSIGHT_CACHE["payload"] is not None:
        return _INSIGHT_CACHE["payload"]
    try:
        raw = json.loads(INSIGHT_CACHE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if raw.get("stamp") == stamp and isinstance(raw.get("payload"), dict):
        _INSIGHT_CACHE.update(stamp=stamp, payload=raw["payload"])
        return raw["payload"]
    return None


def _build_insight(stamp):
    payload = {"ok": True, **build_insight_payload(),
               "source": "metrics.db + review_index.db"}
    _INSIGHT_CACHE.update(stamp=stamp, payload=payload)
    try:
        INSIGHT_CACHE_FILE.write_text(
            json.dumps({"stamp": stamp, "payload": payload}, ensure_ascii=False),
            encoding="utf-8")
    except OSError:
        pass
    return payload


def _warm_insight():
    """启动时预热洞察缓存（冷算实测约 3 秒，2026-12-05 复测；不阻塞页面）。"""
    stamp = _insight_stamp()
    if _load_cached_insight(stamp) is not None:
        return
    try:
        with _INSIGHT_LOCK:
            if _load_cached_insight(stamp) is None:
                _build_insight(stamp)
    except Exception:
        traceback.print_exc()


def insight_payload():
    """关键洞察：复用离线导出脚本的同一套取数函数，避免页面与报告口径分叉。"""
    stamp = _insight_stamp()
    cached = _load_cached_insight(stamp)
    if cached is not None:
        return cached
    with _INSIGHT_LOCK:
        cached = _load_cached_insight(stamp)
        if cached is not None:
            return cached
        return _build_insight(stamp)


def static_file(name: str) -> Path | None:
    """把请求路径映射到 web/ 下的真实文件；越界一律返回 None（由调用方回 404）。

    旧写法用 str(path).startswith(str(STATIC.resolve()))，`../web-evil/x` 这种
    兄弟目录能通过（前缀相同）；改用 commonpath 比较真实目录边界，跨盘符也拦。
    """
    root = STATIC.resolve()
    try:
        path = (root / name.lstrip("/")).resolve()
    except OSError:
        return None
    try:
        common = os.path.commonpath([os.path.normcase(str(root)),
                                     os.path.normcase(str(path))])
    except ValueError:          # Windows: 不同盘符，必然越界
        return None
    if common != os.path.normcase(str(root)):
        return None
    return path if path.is_file() else None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print(f"[http] {self.address_string()} {fmt % args}", flush=True)

    def _send(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if _CORS_ORIGIN:
                self.send_header("Access-Control-Allow-Origin", _CORS_ORIGIN)
                self.send_header("Vary", "Origin")
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            # 浏览器刷新/关闭会先断开连接，此时 write 抛 10053 属正常现象，
            # 静默收尾即可；不要再把异常抛回 socketserver 刷一屏 traceback。
            pass

    def _static(self, name):
        # 浏览器每次都来要最新页面，避免改完前端后一直显示缓存旧版
        if name == "/favicon.ico":
            self.send_response(204)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if name in ("", "/", "/index.html"):
            name = "index.html"
        path = static_file(name)
        if path is None:
            self.send_error(404)
            return
        ctype = "text/html; charset=utf-8" if path.suffix == ".html" else \
                "application/javascript; charset=utf-8" if path.suffix == ".js" else \
                "text/css; charset=utf-8" if path.suffix == ".css" else "application/octet-stream"
        body = path.read_bytes()
        try:
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass  # 页面关得比 1MB 的 HTML 传完更快时属正常现象

    def do_GET(self):
        u = urlparse(self.path)
        if not u.path.startswith("/api/"):
            return self._static(u.path)
        q = parse_qs(u.query)
        one = lambda k, d=None: (q.get(k) or [d])[0]
        try:
            if u.path == "/api/categories":
                return self._send(200, categories_payload())
            if u.path == "/api/aspects":
                return self._send(200, aspects_payload(one("cat_l1")))
            if u.path == "/api/negatives":
                return self._send(200, negatives_payload(
                    one("cat_l1"), one("aspect"), int(one("limit", "10"))))
            if u.path == "/api/top-products":
                return self._send(200, top_products_payload(
                    one("cat_l1"), int(one("limit", "10"))))
            if u.path == "/api/evidence":
                return self._send(200, evidence_payload(one("source_id", "")))
            if u.path == "/api/profile":
                return self._send(200, profile_payload())
            if u.path == "/api/insight":
                return self._send(200, insight_payload())
            if u.path == "/api/model-config":
                return self._send(200, answerer_state())
            return self._send(404, {"ok": False, "error": "未知接口"})
        except (QueryMetricsError, SearchReviewsError, GetEvidenceError, ValueError) as e:
            return self._send(400, {"ok": False, "error": str(e)})
        except Exception as e:
            # 先把真正的原因留在终端，避免只看到 10053 却不知道哪个接口为什么失败
            print(f"[error] {self.command} {u.path}: {type(e).__name__}: {e}", flush=True)
            traceback.print_exc()
            return self._send(500, {"ok": False, "error": f"{type(e).__name__}: {e}"})

    def do_POST(self):
        u = urlparse(self.path)
        if u.path not in ("/api/ask", "/api/model-config", "/api/model-config/test",
                          "/api/model-config/cache"):
            return self._send(404, {"ok": False, "error": "未知接口"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
            data = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
            if not isinstance(data, dict):
                return self._send(400, {"ok": False, "error": "请求体需为对象"})

            # ---- 模型配置（T24）：保存 / 测试连接 / 清缓存 ----
            if u.path == "/api/model-config":
                return self._send(200, save_model_config(data))
            if u.path == "/api/model-config/test":
                return self._send(200, test_model_config(data))
            if u.path == "/api/model-config/cache":
                return self._send(200, clear_answer_cache())

            question = (data.get("question") or "").strip()
            if not question or len(question) > 200:
                return self._send(400, {"ok": False, "error": "question 需 1-200 字"})
            # 身份白名单：非法值回落为 None，与默认契约一致，不报错打断问答
            role = data.get("role")
            if role not in VALID_ROLES:
                role = None
            # 每次请求读当前作答器：页面改了配置立刻生效，不需要重启
            out = run_agent(question, role=role, answerer=_ANSWERER,
                            answer_cache=ANSWER_CACHE)
            metrics = []
            for c in out["trace"]["tool_calls"]:
                if c["tool"] != "query_metrics" or not c.get("ok"):
                    continue
                res = c.get("result") or {}
                if res.get("rows"):
                    metrics.append({
                        "table": res.get("table"),
                        "rows": res["rows"],
                        "definition": (res.get("definitions") or {}).get(res.get("table")),
                    })
            return self._send(200, {
                "ok": True, "answer": out["answer"], "rejected": out["rejected"],
                "role": out["trace"]["role"],
                # T23：解读段单独回传，前端把它排在指标表之前；模板兜底时为 null
                "narrative": out.get("narrative"),
                "answerer": out.get("answerer"),
                "answerer_fallback_reason": out["trace"].get("answerer_fallback_reason"),
                # T24：hit=命中本机缓存；miss=重新生成；expired=旧缓存失配已重建
                "answerer_cache": out["trace"].get("answerer_cache"),
                # T10：降级与原因一并回传，前端据此显示「仅指标、无原文编号」的标记
                "degraded": out["trace"]["guardrail"].get("degraded", False),
                "guardrail_reason": out["trace"]["guardrail"].get("reason"),
                "evidence_ids": out["trace"]["evidence_ids"],
                "metrics": metrics,
                "tool_calls": [{"call_id": c["call_id"], "tool": c["tool"],
                                "params": c["params"], "ok": c["ok"]}
                               for c in out["trace"]["tool_calls"]],
                "consistency": out["trace"]["guardrail"]["consistency"],
                "elapsed": out["trace"]["elapsed"],
            })
        except Exception as e:
            # 先把真正的原因留在终端，避免只看到 10053 却不知道哪个接口为什么失败
            print(f"[error] {self.command} {u.path}: {type(e).__name__}: {e}", flush=True)
            traceback.print_exc()
            return self._send(500, {"ok": False, "error": f"{type(e).__name__}: {e}"})


def _warm_evidence_count():
    """启动时把 406 万行的 COUNT 预热掉（2026-12-05 实测首调 5.1 秒），失败不影响服务。"""
    try:
        evidence_count()
    except Exception:
        traceback.print_exc()


def main():
    ap = argparse.ArgumentParser(description="评论洞察页面后端")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--cors-origin", default="",
                    help="跨端口调试时才需要，例如 http://127.0.0.1:3000；默认不发 CORS 头")
    ap.add_argument("--answerer", choices=["auto", "llm", "template"], default="auto",
                    help="auto=按页面配置/环境变量用模型、失败回落模板（默认）；template=只用模板")
    args = ap.parse_args()
    rebuild_answerer(args.answerer)
    set_cors_origin(args.cors_origin)
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    threading.Thread(target=_warm_insight, daemon=True).start()
    threading.Thread(target=_warm_evidence_count, daemon=True).start()
    state = answerer_state()
    if state["active"]:
        print(f"作答器：{state['source']} / {state['model']}"
              f"（{state['state']}；失败或校验不过时回落模板版）", flush=True)
    else:
        print(f"作答器：模板版（{state['state']}）｜页面右上「模型设置」可配置", flush=True)
    print(f"页面服务已启动: http://127.0.0.1:{args.port}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("已停止", flush=True)
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
