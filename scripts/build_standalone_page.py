"""把页面打包成单文件 HTML（离线预览 / 手机预览可用）。

页面只保留实时模式：样式、ECharts、业务逻辑内联；
画像与洞察数据由本地服务接口提供，不打包任何静态数据快照。

运行：python scripts/build_standalone_page.py
产出：web/index.html（正式首页，自包含）
"""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"


def _check_js_syntax(script: str) -> None:
    """构建前检查页面 JS 的语法。

    页面里 `app.js` 与内联 `EXTRA_JS` 在同一个 <script> 内，作用域共享：
    一个重复的 const、少一个括号，都会让整页白屏，而 Python 侧完全看不出来
    （2026-12-05 T04 就踩到过：新增 const shortL3 与已有同名变量冲突）。
    找不到 node 时跳过并明确提示，不阻塞构建。
    """
    node = shutil.which("node")
    if not node:
        print("（未检测到 node，跳过 JS 语法检查）")
        return
    tmp = tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8")
    try:
        tmp.write(script)
        tmp.close()
        r = subprocess.run([node, "--check", tmp.name], capture_output=True, text=True)
        if r.returncode != 0:
            raise SystemExit(
                "JS 语法检查未通过（这样上线会整页白屏，已中止构建）：\n" + (r.stderr or "").strip())
    finally:
        os.unlink(tmp.name)


def read(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8")


def main() -> None:
    echarts = read("vendor/echarts.min.js")
    app = read("app.js")
    css = read("style.css")
    _check_js_syntax(app + "\n" + EXTRA_JS)

    # 从干净的模板抽结构（不从产物抽，保证脚本可重复运行）
    import re
    html = read("template.html")
    body_start = html.index("<body>") + len("<body>")
    body_end = html.index("</body>")
    body = html[body_start:body_end]
    body = re.sub(r'<script src="[^"]*"></script>\s*', "", body)

    out = (
        "<!DOCTYPE html>\n<html lang=\"zh-CN\">\n<head>\n"
        '<meta charset="UTF-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        "<title>电商评论洞察分析平台</title>\n"
        "<style>\n" + css + "\n</style>\n</head>\n<body>\n"
        + body
        + "\n<script>\n" + echarts + "\n</script>\n"
        + "<script>\n" + app + "\n" + EXTRA_JS + "\n</script>\n"
        + "</body>\n</html>\n"
    )
    (WEB / "index.html").write_text(out, encoding="utf-8")
    print(f"单文件已生成: web/index.html ({len(out) / 1024:.0f} KB)")


EXTRA_JS = r"""
/* ============================================================
   报告页：结论摘要 / 数据概览 / 用户结构 / 洞察报告
   数字全部来自 /api/insight 与 /api/profile，不在前端重新计算
   ============================================================ */
let ovCharts = [];
let insCharts = [];

/* 结论区的「查看原文」按钮：一次列出该组全部证据，而不是只弹第一条。
   数据来自 /api/insight 已加载的 INSIGHT_DATA.evidence，逐条可点编号回到单行原文。 */
function showEvidenceGroup(group) {
  const D = window.INSIGHT_DATA;
  const list = (D && D.evidence && D.evidence[group]) || [];
  const label = { service: '服务售后', finance: '投资理财', quality: '标注噪音' }[group] || group;
  document.getElementById('drawerMeta').textContent = label + ' · 共 ' + list.length + ' 条原文';
  // 附上该组评论所属品类的指标值（取自已加载指标表，不另发请求、不臆测方面）
  const firstCat = list.length ? list[0].cat_l1 : null;
  document.getElementById('drawerInfo').innerHTML =
    (typeof drawerMetricHtml === 'function') ? drawerMetricHtml(firstCat, null) : '';
  const body = document.getElementById('drawerBody');
  if (!list.length) {
    body.className = 'drawer-body';
    body.textContent = '该组没有可展示的原文。';
  } else {
    body.className = 'drawer-body group-body';
    body.innerHTML = list.map((e, i) =>
      '<article class="ev-card">' +
        '<div class="ev-card-head">' +
          '<span class="no">' + (i + 1) + '</span>' +
          '<span class="sid" onclick="showEvidence(\'' + esc(e.source_id) + '\')">' +
            esc(e.source_id) + '</span>' +
          '<span class="star">' + esc(e.rating) + ' 星</span>' +
        '</div>' +
        '<div class="meta">' + esc(e.cat_l1 || '') + (e.product_name ? ' · ' + esc(e.product_name) : '') +
          (e.year ? ' · ' + esc(e.year) : '') + '</div>' +
        '<div class="txt">' + esc(e.text || '（该记录无评论正文）') + '</div>' +
      '</article>'
    ).join('');
  }
  openDrawer();
}

const KC = {
  navy: '#16344f', navy2: '#26506f', mid: '#416a89', light: '#8aa6bd',
  pale: '#d5e0e8', red: '#a83a30', muted: '#6f7985',
  grid: '#edf0f3', line: '#e2e5e9', ink: '#151b22'
};
const KFONT = '"Microsoft YaHei","PingFang SC","Segoe UI",sans-serif';
const KTOOLTIP = {
  backgroundColor: '#fff', borderColor: '#e2e5e9', borderWidth: 1, padding: [8, 10],
  textStyle: { color: '#151b22', fontSize: 12 },
  extraCssText: 'box-shadow:0 4px 14px rgba(16,24,40,.12);border-radius:4px;'
};
function kAxis(o) {
  return Object.assign({
    type: 'value', axisLabel: { fontSize: 10.5, color: KC.muted },
    axisLine: { show: true, lineStyle: { color: KC.line } },
    axisTick: { show: false },
    splitLine: { lineStyle: { color: KC.grid } }
  }, o || {});
}
function kCat(items) {
  return {
    type: 'category', data: items,
    axisLabel: { fontSize: 10.5, color: '#4a545f', margin: 10 },
    axisLine: { lineStyle: { color: KC.line } },
    axisTick: { show: false }
  };
}
function kChart(id, opt, bucket) {
  const el = document.getElementById(id);
  if (!el) return null;
  const c = echarts.init(el);
  c.setOption(opt);
  (bucket || ovCharts).push(c);
  return c;
}
const kRate = v => (v * 100).toFixed(2) + '%';
const kRate1 = v => (v * 100).toFixed(1) + '%';

/* ---------- 结论摘要 ---------- */
function initVerdict() {
  const D = window.INSIGHT_DATA, P = window.PROFILE_DATA, host = document.getElementById('verdictHost');
  if (!D || !host) return;
  // 评分总数统一用「清洗后入表」口径，与看板 KPI 同源（category_share 求和），
  // 不再写死 7,202,921（那是进表前的原始行数，与 KPI 的 7,190,765 并存会让人以为对不上）。
  const scoredTotal = P ? P.category_share.reduce((s, r) => s + (r.total || 0), 0) : null;
  const svc = D.aspects[0];
  const l3 = D.l3_worst[0];
  const one = D.breadth_one / D.breadth_total;
  const rest = D.aspects.slice(1).map(a => a.bad_rate);
  const lo = kRate(Math.min.apply(null, rest));
  const hi = kRate(Math.max.apply(null, rest));
  host.innerHTML =
    '<div class="summary">' +
      '<div class="summary-label">结论摘要</div>' +
      '<div class="summary-main">' + D.aspects.length + ' 个评价方面中，<b>' + svc.aspect + '差评率 ' + kRate(svc.bad_rate) +
        '</b> 最高；其余 ' + (D.aspects.length - 1) + ' 项处于 ' + lo + '–' + hi +
        '。评论内容的不满集中在' + svc.aspect + '环节；三级类目中 <b>' + l3.cat + ' ' + kRate(l3.bad_rate) +
        '</b> 为最高。</div>' +
      '<div class="summary-foot">' +
        '<span class="summary-scope">数据范围：主数据清洗后入表 ' +
        (scoredTotal == null ? '—' : scoredTotal.toLocaleString()) +
        ' 条评分 · 方面指标表与三级类目指标表' +
        (P && P.dataset && P.dataset.year_min
          ? ' · Amazon 公开评论 ' + P.dataset.year_min + '–' + P.dataset.year_max + '，仅代表该历史区间'
          : '') +
        ' · <button class="text-btn" onclick="openDataNote()">这批数据是什么 ›</button></span>' +
        '<span>' +
          '<button class="text-btn" onclick="showEvidenceGroup(\'service\')">查看服务售后原文（' +
            D.evidence.service.length + ' 条）</button>' +
          '<span style="color:#d5dbe1;margin:0 8px">|</span>' +
          '<button class="text-btn" onclick="showEvidenceGroup(\'finance\')">查看投资理财原文（' +
            D.evidence.finance.length + ' 条）</button>' +
        '</span>' +
      '</div>' +
    '</div>';
}

/* ---------- 数据概览 / 用户结构 ---------- */
function initOverview() {
  const P = window.PROFILE_DATA;
  if (!P) return;
  const host = document.getElementById('overviewHost');
  if (!host) return;

  /* ---- T04：本节数字一律取自 P（与下方图表同一数组），前端只做格式，不做口径计算 ---- */
  const cshare = P.category_share.slice().sort((a, b) => b.total - a.total);
  const rd5 = P.rating_dist.filter(r => r.rating === 5)[0] || null;
  const rd45 = P.rating_dist.filter(r => r.rating >= 4).reduce((s, r) => s + r.pct, 0);
  const uTotal = P.frequency.reduce((s, r) => s + r.users, 0) || 1;
  const cTotal = P.frequency.reduce((s, r) => s + r.reviews, 0) || 1;
  const f1 = P.frequency.filter(r => r.frequency_band === '1次')[0] || null;
  // 「11 次以上」= 11-50次 + 50次以上，两档占比相加即可（各自已是算好的比例）
  const f11 = P.frequency.filter(r => r.frequency_band === '11-50次' || r.frequency_band === '50次以上');
  const f11u = f11.reduce((s, r) => s + r.user_pct, 0);
  const f11c = f11.reduce((s, r) => s + r.review_pct, 0);
  // 评分总数与结论摘要同源（category_share 求和 = 清洗后入表数），不写死
  const scoredTotal = P.category_share.reduce((s, r) => s + (r.total || 0), 0);
  // 数据集说明卡：规模数字来自 /api/profile 的 dataset 块（现算），页面不写死
  const DS = P.dataset || {};
  const nf = n => (n || n === 0 ? Number(n).toLocaleString() : '—');
  const dsStats = [
    [nf(DS.ratings), '条评分'],
    [nf(DS.with_comment), '条带文字评论'],
    [nf(DS.products), '件商品'],
    [nf(DS.cat_l1) + ' / ' + nf(DS.cat_l3), '一级 / 三级类目'],
    [nf(DS.users), '个匿名买家']
  ].map(x => '<div class="ds-stat"><b>' + x[0] + '</b><span>' + x[1] + '</span></div>').join('');

  host.innerHTML =
    '<div class="section-head"><h2>数据概览</h2>' +
      '<span class="section-meta">评分 ' + scoredTotal.toLocaleString() + ' 条 · 一级类目 ' +
        P.category_share.length + ' 个 · 2000–2014</span></div>' +
    '<div class="report-card wide"><div class="card-head"><h3>这批数据是什么</h3>' +
      '<span class="src-flag">数据说明</span></div>' +
      '<p class="finding">Amazon 公开商品评论数据集（yf_amazon 四文件版），' +
        (DS.year_min && DS.year_max ? DS.year_min + '–' + DS.year_max + ' 年的真实买家评论' : '公开的历年真实买家评论') +
        '。评论区看不到原始文件，本页所有数字与结论都由这批数据算出，不含任何买家身份信息。</p>' +
      '<div class="ds-stats">' + dsStats + '</div>' +
      '<ul class="ds-list">' +
        '<li><b>一条记录有什么</b>：星级（1–5 星）、评论时间、评论文字（可能为空）、商品名与三级类目链。</li>' +
        '<li><b>数据里没有什么</b>：价格、销量、上下架时间、买家画像。所以本页不给购买推荐、不判断因果，' +
          '也不回答「现在卖得怎么样」。</li>' +
        '<li><b>能回答什么</b>：某个类目或商品在八个方面上的口碑、哪个方面最差、差评原话是哪几条——每条都能按编号回查。</li>' +
      '</ul></div>' +
    '<p class="section-note">展示评分在类目与星级上的分布，以及评论贡献的用户结构。所有数字取自指标表，未在前端重新计算。</p>' +
    '<div class="ov-grid">' +
      '<div class="report-card"><div class="card-head"><h3>一级类目评分量分布</h3>' +
        '<span class="src-flag">category_l1_metrics</span></div>' +
        '<p class="finding">' + cshare[0].cat_l1 + '占全部评分的 ' + kRate1(cshare[0].share) +
        '，类目结构高度集中；占比按评分条数计算。</p>' +
        '<div id="ovCat" class="ov-chart" style="height:340px"></div></div>' +
      '<div class="report-card"><div class="card-head"><h3>评分星级分布</h3>' +
        '<span class="src-flag">rating_distribution</span></div>' +
        '<p class="finding">5 星占 ' + (rd5 ? kRate1(rd5.pct) : '—') + '，4–5 星合计 ' + kRate1(rd45) +
        '；评分高度集中于高分区间，好评率作为区分指标的空间有限。</p>' +
        '<div id="ovRating" class="ov-chart" style="height:340px"></div></div>' +
    '</div>' +
    '<div class="section-head"><h2>用户结构</h2>' +
      '<span class="section-meta">去重用户 ' + uTotal.toLocaleString() + ' 人 · 人均评论 ' +
        ((P.mapped_reviews || cTotal) / uTotal).toFixed(2) + ' 条</span></div>' +
    '<p class="section-note">按评论次数将 ' + uTotal.toLocaleString() +
      ' 个匿名用户分组。<b>用户占比</b>为该群体人数占比，<b>评论占比</b>为该群体贡献的评论占比，两者差值反映评论活跃程度。</p>' +
    '<div class="ov-grid">' +
      '<div class="report-card"><div class="card-head"><h3>用户占比与评论占比</h3>' +
        '<span class="src-flag">user_frequency_metrics</span></div>' +
        '<p class="finding">仅评论 1 条的用户占 ' + (f1 ? kRate1(f1.user_pct) : '—') + '，仅贡献 ' +
        (f1 ? kRate1(f1.review_pct) : '—') + ' 的评论；评论 11 次以上的用户占 ' + kRate1(f11u) +
        '，贡献 ' + kRate1(f11c) + ' 的评论。</p>' +
        '<div id="ovFreq" class="ov-chart" style="height:300px"></div></div>' +
      '<div class="report-card"><div class="card-head"><h3>评论杠杆倍数</h3>' +
        '<span class="src-flag">user_frequency_metrics</span></div>' +
        '<p class="finding">杠杆倍数＝评论占比 ÷ 用户占比。1 倍为平均水平，数值越高表示该群体人均贡献越多。</p>' +
        '<div id="ovLev" class="ov-chart" style="height:300px"></div></div>' +
    '</div>' +
    '<div class="report-card wide"><div class="card-head"><h3>典型用户档案</h3>' +
      '<span class="src-flag">user_profile_metrics</span></div>' +
      '<p class="finding">数据集仅提供匿名编号，无昵称字段；“代表发言”取自该用户的真实评论标题，点击编号可查看画像。</p>' +
      '<div id="userTables"></div></div>';

  // 类目评分量：横向条形，避免环形图在大占比下失真
  const cs = P.category_share.slice().sort((a, b) => b.total - a.total);
  kChart('ovCat', {
    tooltip: Object.assign({}, KTOOLTIP, {
      trigger: 'axis', axisPointer: { type: 'shadow' },
      formatter: p => {
        const r = cs[p[0].dataIndex];
        return '<div style="font-weight:600">' + r.cat_l1 + '</div>' +
          '评分 ' + Number(r.total).toLocaleString() + ' 条 · 占比 ' + kRate1(r.share);
      }
    }),
    grid: { left: 128, right: 54, top: 4, bottom: 22 },
    xAxis: kAxis({ axisLabel: { formatter: v => (v * 100).toFixed(0) + '%', fontSize: 10.5, color: KC.muted } }),
    yAxis: kCat(cs.map(r => r.cat_l1).reverse()),
    series: [{
      type: 'bar', barWidth: '55%',
      data: cs.slice().reverse().map((r, i) => ({
        value: r.share,
        itemStyle: { color: i === cs.length - 1 ? KC.navy : KC.mid, borderRadius: [0, 2, 2, 0] }
      })),
      label: {
        show: true, position: 'right', distance: 5, fontSize: 10, color: KC.muted,
        formatter: p => kRate1(p.value)
      }
    }]
  });

  // 星级分布：单色语义（1–2 星红 / 3 星灰 / 4–5 星深蓝）
  const rd = P.rating_dist.filter(r => r.rating >= 1);
  const totalRating = rd.reduce((s, r) => s + r.count, 0);
  kChart('ovRating', {
    tooltip: Object.assign({}, KTOOLTIP, {
      trigger: 'axis', axisPointer: { type: 'shadow' },
      formatter: p => {
        const r = rd[p[0].dataIndex];
        return r.rating + ' 星<br/>' + Number(r.count).toLocaleString() + ' 条 · ' +
          (r.count / totalRating * 100).toFixed(2) + '%';
      }
    }),
    grid: { left: 56, right: 24, top: 26, bottom: 24 },
    xAxis: kCat(rd.map(r => String(r.rating).replace('.0', '') + ' 星')),
    yAxis: kAxis({ axisLabel: { formatter: v => (v / 10000).toFixed(0) + ' 万', fontSize: 10.5, color: KC.muted } }),
    series: [{
      type: 'bar', barWidth: '46%',
      data: rd.map(r => {
        const v = r.count;
        const color = r.rating <= 2 ? KC.red : r.rating === 3 ? KC.light : KC.navy2;
        return { value: v, itemStyle: { color: color, borderRadius: [2, 2, 0, 0] } };
      }),
      label: {
        show: true, position: 'top', fontSize: 10, color: KC.muted,
        formatter: p => (p.value / totalRating * 100).toFixed(1) + '%'
      }
    }]
  });

  // 用户占比 vs 评论占比
  const fq = P.frequency;
  kChart('ovFreq', {
    tooltip: Object.assign({}, KTOOLTIP, { trigger: 'axis', axisPointer: { type: 'shadow' } }),
    legend: {
      data: ['用户占比', '评论占比'], top: 0, right: 0, itemWidth: 10, itemHeight: 10,
      textStyle: { color: KC.muted, fontSize: 11 }
    },
    grid: { left: 48, right: 18, top: 30, bottom: 24 },
    xAxis: kCat(fq.map(r => r.frequency_band)),
    yAxis: kAxis({ axisLabel: { formatter: v => (v * 100).toFixed(0) + '%', fontSize: 10.5, color: KC.muted } }),
    series: [
      { name: '用户占比', type: 'bar', data: fq.map(r => r.user_pct), barWidth: '26%',
        itemStyle: { color: KC.navy } },
      { name: '评论占比', type: 'bar', data: fq.map(r => r.review_pct), barWidth: '26%',
        itemStyle: { color: KC.light } }
    ]
  });

  // 评论杠杆
  const lev = fq.map(r => r.user_pct ? +(r.review_pct / r.user_pct).toFixed(1) : 0);
  kChart('ovLev', {
    tooltip: Object.assign({}, KTOOLTIP, {
      trigger: 'axis', axisPointer: { type: 'shadow' },
      formatter: ps => ps[0].name + '<br/>评论杠杆 ' + ps[0].value + ' 倍（1 倍为人均平均）'
    }),
    grid: { left: 44, right: 18, top: 26, bottom: 24 },
    xAxis: kCat(fq.map(r => r.frequency_band)),
    yAxis: kAxis({ axisLabel: { formatter: v => v + 'x', fontSize: 10.5, color: KC.muted } }),
    series: [{
      name: '评论杠杆', type: 'bar', data: lev, barWidth: '42%',
      itemStyle: { color: KC.mid, borderRadius: [2, 2, 0, 0] },
      markLine: {
        silent: true, symbol: 'none', data: [{ yAxis: 1 }],
        lineStyle: { color: KC.muted, type: 'dashed', width: 1 },
        label: { show: false }
      }
    }]
  });

  // 典型用户表
  const tu = P.typical_users || {};
  const tbl = (title, rows) =>
    '<div style="font-size:11.5px;font-weight:600;margin:10px 0 2px">' + title + '</div>' +
    '<div class="table-wrap"><table class="user-table"><thead><tr><th>用户编号</th><th>评论数</th>' +
    '<th>均分</th><th>常买类目</th><th>代表发言（评论标题）</th></tr></thead><tbody>' +
    rows.map(u => '<tr><td class="uid" onclick="askUser(' + u.userId + ')">' + u.userId + '</td>' +
      '<td>' + u.reviews.toLocaleString() + '</td><td>' + u.avg_rating + '</td>' +
      '<td>' + esc(u.top_cat) + '（' + u.n_cats + ' 类）</td>' +
      '<td>' + esc(u.sample_title || '—') + '</td></tr>').join('') +
    '</tbody></table></div>';
  document.getElementById('userTables').innerHTML =
    tbl('评论量最高用户', tu.most_reviews || []) +
    tbl('涉猎类目最广用户', tu.most_categories || []);
}

function askUser(uid) {
  switchTab('workbench');
  const q = '用户 ' + uid + ' 的画像';
  const P = window.PROFILE_DATA;
  const u = (P.typical_users.most_reviews.concat(P.typical_users.most_categories)).find(x => x.userId === uid);
  if (!u) { document.getElementById('question').value = q; ask(); return; }
  pushUser(q);
  const box = document.createElement('div');
  box.className = 'msg agent';
  box.innerHTML =
    '<div class="msg-head"><span>指标问答 · 回答</span><span>用户画像</span></div>' +
    '<div class="msg-body"><section class="ans-section">' +
      '<div class="ans-title"><span><b>用户画像</b></span><span>来源：user_profile_metrics</span></div>' +
      '<table class="ans-table"><tbody>' +
        '<tr><td>用户编号</td><td class="num">' + u.userId + '</td></tr>' +
        '<tr><td>评论总数</td><td class="num">' + u.reviews.toLocaleString() + ' 条</td></tr>' +
        '<tr><td>平均评分</td><td class="num">' + u.avg_rating + ' 星</td></tr>' +
        '<tr><td>差评占比</td><td class="num">' + (u.neg_rate * 100).toFixed(2) + '%</td></tr>' +
        '<tr><td>常买类目</td><td class="num">' + esc(u.top_cat) + '（' + u.top_cat_n.toLocaleString() + ' 条）</td></tr>' +
        '<tr><td>涉猎类目数</td><td class="num">' + u.n_cats + ' 个一级类目</td></tr>' +
        '<tr><td>代表发言</td><td class="num">' + esc(u.sample_title || '（无评论标题）') + '</td></tr>' +
      '</tbody></table>' +
      '<div style="font-size:10.5px;color:#6f7985;margin-top:7px">代表发言为评论标题，非用户昵称。</div>' +
    '</section></div>';
  document.getElementById('chat').appendChild(box);
  document.getElementById('chat').scrollTop = document.getElementById('chat').scrollHeight;
  document.getElementById('question').value = '';
}

/* ---------- 洞察报告 ---------- */
function eviRow(group, label) {
  const E = (window.INSIGHT_DATA.evidence || {})[group] || [];
  if (!E.length) return '';
  return '<div class="evi-row"><span class="lbl">' + (label || '评论证据') + '</span>' +
    E.map(e => '<span class="evi-chip" onclick="showEvidence(\'' + e.source_id + '\')">' +
      esc(e.source_id) + '</span>').join('') + '</div>';
}

function initInsights() {
  const D = window.INSIGHT_DATA;
  if (!D) return;
  const host = document.getElementById('insightHost');
  if (!host) return;

  /* ---- T04：页面不写死任何业务数字，全部从 INSIGHT_DATA 按名称取 ----
     一律按「名称」查、不按数组下标：category_pain 只覆盖 6 个品类，
     activity / l3_best 的顺序也会随数据变化，按下标取会静默错位。 */
  const byCat = cat => (D.category_pain || []).filter(x => x.cat === cat)[0] || null;
  const topAspect = cat => { const r = byCat(cat); return (r && r.items && r.items[0]) || null; };
  const byBand = band => (D.activity || []).filter(x => x.band === band)[0] || null;
  const rate2 = row => (row && row.bad_rate != null) ? kRate(row.bad_rate) : '—';
  const star = row => (row && row.avg_rating != null) ? Number(row.avg_rating).toFixed(3) + ' 星' : '—';
  const aTop = (D.aspects || [])[0] || null;
  const aRest = (D.aspects || []).slice(1).map(x => x.bad_rate).filter(v => v != null);
  const aLo = aRest.length ? Math.min.apply(null, aRest) : null;
  const aHi = aRest.length ? Math.max.apply(null, aRest) : null;
  const pain3 = ['手机/数码', '电脑/办公', '美妆个护'].map(c => {
    const r = topAspect(c);
    return r ? c + ' ' + r.aspect + ' <b>' + kRate1(r.bad_rate) + '</b>' : '';
  }).filter(Boolean).join('、');
  const cloth = topAspect('服饰服装');
  const actOne = byBand('只评1条'), actMid = byBand('11-100条');
  const l3w = (D.l3_worst || [])[0] || null;
  const l3b = (D.l3_best || []).filter(x => (x.cat || '').indexOf('进口巧克力') >= 0)[0] || null;
  const l3Short = s => (s && s.cat) ? s.cat.split('/').pop() : '—';

  host.innerHTML =
    '<div class="section-head"><h2>洞察报告</h2>' +
      '<span class="section-meta"></span></div>' +
    '<p class="section-note">以下结论均基于主数据全量指标表计算，可在对应图表下方调取来源编号核对原文。' +
      '早期年份样本量过低，因此不绘制时间趋势图；此处仅说明数据分布。</p>' +
    '<div class="report-grid">' +

      '<div class="report-card" id="chain-aspect"><div class="card-head">' +
        '<h3><span class="no">01</span>' + (aTop ? aTop.aspect : '—') + '是主要不满来源</h3>' +
        '<span class="src-flag">aspect_l1_metrics</span></div>' +
        '<p class="finding">共 ' + (D.aspects || []).length + ' 个方面中，<b>' +
        (aTop ? aTop.aspect + '差评率 ' + kRate(aTop.bad_rate) : '—') +
        '</b> 最高；其余 ' + Math.max((D.aspects || []).length - 1, 0) + ' 项处于 ' +
        (aLo != null ? kRate(aLo) : '—') + '–' + (aHi != null ? kRate(aHi) : '—') +
        '。评论内容的不满主要集中在' + (aTop ? aTop.aspect : '该') + '环节。</p>' +
        '<div id="insAspect" class="report-chart"></div>' + eviRow('service') + '</div>' +

      '<div class="report-card wide"><div class="card-head">' +
        '<h3><span class="no">01b</span>方面情感构成：正 / 中 / 负</h3>' +
        '<span class="src-flag">aspect_l1_metrics</span></div>' +
        '<p class="finding">同一方面里，正面、中性、负面各占多少，比单看差评率更能看清构成。' +
        '差评率只把「负面 ÷（正面+负面）」，3 星中性不进分母；这里把中性单独列出，' +
        '三者相加为 100%。</p>' +
        '<div id="insAspectMix" class="report-chart tall"></div></div>' +

      '<div class="report-card"><div class="card-head">' +
        '<h3><span class="no">02</span>各品类痛点存在结构性差异</h3>' +
        '<span class="src-flag">aspect_l1_metrics</span></div>' +
        '<p class="finding">' + pain3 + '；' +
        (cloth ? '服饰服装则以' + cloth.aspect + '为主（<b>' + kRate1(cloth.bad_rate) + '</b>）' : '服饰服装的痛点相对分散') +
        '。方面分析应按品类分别进行。</p>' +
        '<div id="insPain" class="report-chart"></div></div>' +

      '<div class="report-card"><div class="card-head">' +
        '<h3><span class="no">03</span>评论活跃度与评分倾向</h3>' +
        '<span class="src-flag">user_profile_metrics</span></div>' +
        '<p class="finding">仅评论 1 条的用户平均 <b>' + star(actOne) + '</b>、差评率 <b>' + rate2(actOne) + '</b>；' +
        '评论 11–100 条的用户平均 <b>' + star(actMid) + '</b>、差评率 <b>' + rate2(actMid) + '</b>。活跃用户的评分倾向相对宽松。</p>' +
        '<div id="insActivity" class="report-chart"></div></div>' +

      '<div class="report-card" id="chain-l3"><div class="card-head">' +
        '<h3><span class="no">04</span>三级类目口碑差异</h3>' +
        '<span class="src-flag">category_l3_metrics</span></div>' +
        '<p class="finding">' + l3Short(l3w) + '差评率 <b>' + rate2(l3w) + '</b>' +
        (l3w && l3w.total != null ? '（' + l3w.total.toLocaleString() + ' 条）' : '') + '最高，' +
        l3Short(l3b) + ' <b>' + rate2(l3b) + '</b> 最低。' +
        '入榜门槛为每类至少 ' + D.l3_threshold.toLocaleString() + ' 条评论，共 ' + D.l3_count +
        ' 个三级类目纳入比较。</p>' +
        '<div id="insL3" class="report-chart"></div>' + eviRow('finance') + '</div>' +

      '<div class="report-card wide"><div class="card-head">' +
        '<h3><span class="no">05</span>用户类目集中度</h3>' +
        '<span class="src-flag">user_profile_metrics</span></div>' +
        '<p class="finding"><b>' + kRate(D.breadth_one / D.breadth_total) +
        '</b> 的用户仅在一个一级类目活动，涉猎全部 15 个类目的用户为 <b>' + D.breadth_all.toLocaleString() +
        '</b> 人。常买类目可作为用户画像的有效维度。</p>' +
        '<div id="insBreadth" class="report-chart"></div></div>' +

      '<div class="report-card wide"><div class="card-head">' +
        '<h3><span class="no">06</span>一级类目内部存在异质性</h3>' +
        '<span class="src-flag">category_l3_metrics</span></div>' +
        '<p class="finding">同一一级类目下三级类目的差评率极差越大，说明类目内部差异越明显。' +
        '<b>图书音像内部极差 ' + kRate(D.spread[0].range) + '</b>（' + D.spread[0].n + ' 个三级类目，最高 ' +
        kRate(D.spread[0].worst) + '、最低 ' + kRate(D.spread[0].best) + '），手机/数码为 ' +
        kRate(D.spread[1].range) + '。一级类目均值会掩盖细分差异。</p>' +
        '<div id="insSpread" class="report-chart tall"></div></div>' +

      '<div class="report-card wide" id="chain-cred"><div class="card-head">' +
        '<h3><span class="no">07</span>数据质量与口径说明</h3>' +
        '<span class="src-flag">category_l1_metrics · product_rank_metrics</span></div>' +
        '<div class="dq-grid">' +
          '<div class="dq-item"><div class="v">' + kRate(D.coverage[0].pct) + '</div>' +
            '<div class="k">' + D.coverage[0].cat + ' 的评论带文字<br/>（最低，方面结论样本量有限）</div></div>' +
          '<div class="dq-item"><div class="v">' + kRate(D.coverage[1].pct) + '</div>' +
            '<div class="k">' + D.coverage[1].cat + ' 的评论带文字<br/>（最高）</div></div>' +
          '<div class="dq-item"><div class="v">' + (D.comparable / D.products_total * 100).toFixed(2) + '%</div>' +
            '<div class="k">' + D.comparable.toLocaleString() + ' / ' + D.products_total.toLocaleString() +
            ' 商品达到可比较门槛</div></div>' +
          '<div class="dq-item"><div class="v">' + D.dup_names.toLocaleString() + '</div>' +
            '<div class="k">商品名对应多个编号<br/>（同名商品被拆分）</div></div>' +
        '</div>' +
        '<div class="note-box"><b>标注噪声：</b>数据中存在 1 星评分配正面文字的样本，例如' +
          '<span class="evi-chip" onclick="showEvidence(\'' + D.evidence.quality[0].source_id +
          '\')" style="margin:0 4px">' + D.evidence.quality[0].source_id + '</span>' +
          '写的是“感觉物流配送明显提高了，很快就可以收到，好!”。这是方面正负判断存在误判的原因之一，报告按数据分布特征如实说明。</div></div>' +

      '<div class="report-card wide"><div class="card-head">' +
        '<h3><span class="no">08</span>品类 × 方面差评率热力图</h3>' +
        '<span class="src-flag">aspect_l1_metrics · ' + (D.cat_aspect || []).length + ' 组合</span></div>' +
        '<p class="finding">一格 = 一个品类在该方面的差评率。<b>颜色越深，差评越集中</b>；' +
        '悬浮可看该格的提及数。低置信格（提及 &lt; 5）标灰，不参与比较。' +
        '这张图把「哪个品类的哪个方面最差」压缩到一眼可见。</p>' +
        '<div id="insHeatCA" class="report-chart heat"></div></div>' +

    '</div>';

  // 标题里的小节数按实际渲染出的编号卡计算，加卡减卡不用改文案
  const metaEl = host.querySelector('.section-meta');
  if (metaEl) {
    metaEl.textContent = host.querySelectorAll('.report-card .no').length + ' 组结论 · 全部可回溯原始评论';
  }

  const axisLabelStyle = { fontSize: 10.5, color: KC.muted };

  // 01 八方面差评率
  kChart('insAspect', {
    tooltip: Object.assign({}, KTOOLTIP, {
      trigger: 'axis', axisPointer: { type: 'shadow' },
      formatter: ps => ps[0].name + '<br/>差评率 ' + kRate(ps[0].value)
    }),
    grid: { left: 68, right: 48, top: 8, bottom: 22 },
    xAxis: kAxis({ axisLabel: { formatter: v => (v * 100).toFixed(0) + '%', fontSize: 10.5, color: KC.muted } }),
    yAxis: kCat(D.aspects.map(a => a.aspect).reverse()),
    series: [{
      type: 'bar', barWidth: '52%',
      data: D.aspects.slice().reverse().map(a => ({
        value: a.bad_rate,
        itemStyle: { color: a.bad_rate > 0.2 ? KC.red : KC.navy2, borderRadius: [0, 2, 2, 0] }
      })),
      label: { show: true, position: 'right', distance: 5, fontSize: 10, color: KC.muted,
        formatter: p => kRate1(p.value) }
    }]
  }, insCharts);

  // 02 各品类最痛方面
  const painCats = D.category_pain;
  const painItems = painCats.slice().reverse();
  kChart('insPain', {
    tooltip: Object.assign({}, KTOOLTIP, {
      trigger: 'axis', axisPointer: { type: 'shadow' },
      formatter: ps => {
        const p = painItems[ps[0].dataIndex];
        return '<div style="font-weight:600">' + p.cat + '</div>' +
          p.items.map(it => it.aspect + ' 差评率 ' + kRate(it.bad_rate) +
            ' · 提及 ' + Number(it.mentions).toLocaleString() + ' 次').join('<br/>');
      }
    }),
    grid: { left: 76, right: 50, top: 28, bottom: 22 },
    xAxis: kAxis({ axisLabel: { formatter: v => (v * 100).toFixed(0) + '%', fontSize: 10.5, color: KC.muted } }),
    yAxis: kCat(painItems.map(p => p.cat)),
    legend: { data: ['最差方面', '次差方面'], top: 0, right: 0, itemWidth: 10, itemHeight: 10,
      textStyle: { color: KC.muted, fontSize: 10.5 } },
    series: [
      { name: '最差方面', type: 'bar', barWidth: '30%',
        data: painItems.map(p => p.items[0].bad_rate),
        itemStyle: { color: KC.red, borderRadius: [0, 2, 2, 0] } },
      { name: '次差方面', type: 'bar', barWidth: '30%',
        data: painItems.map(p => p.items[1] ? p.items[1].bad_rate : 0),
        itemStyle: { color: KC.light, borderRadius: [0, 2, 2, 0] } }
    ]
  }, insCharts);

  // 03 活跃度 × 评分
  const ac = D.activity;
  kChart('insActivity', {
    tooltip: Object.assign({}, KTOOLTIP, {
      trigger: 'axis', axisPointer: { type: 'shadow' },
      formatter: ps => {
        const a = ac[ps[0].dataIndex];
        return '<div style="font-weight:600">' + a.band + '（' + a.users.toLocaleString() + ' 人）</div>' +
          '平均星级 ' + a.avg_rating.toFixed(3) + '<br/>差评率 ' + kRate(a.bad_rate);
      }
    }),
    legend: { top: 0, right: 0, itemWidth: 10, itemHeight: 10,
      textStyle: { color: KC.muted, fontSize: 10.5 } },
    grid: { left: 44, right: 48, top: 30, bottom: 24 },
    xAxis: kCat(ac.map(a => a.band)),
    yAxis: [
      kAxis({ min: 0, max: 0.15, axisLabel: { formatter: v => (v * 100).toFixed(0) + '%', fontSize: 10.5, color: KC.muted } }),
      kAxis({ min: 3.8, max: 4.5, axisLabel: axisLabelStyle, splitLine: { show: false } })
    ],
    series: [
      // 柱从 0 起算，避免截断坐标放大差异；数值由坐标轴与悬浮提示给出
      { name: '差评率', type: 'bar', data: ac.map(a => a.bad_rate), barWidth: '40%',
        itemStyle: { color: KC.navy, borderRadius: [2, 2, 0, 0] } },
      { name: '平均星级', type: 'line', yAxisIndex: 1, data: ac.map(a => a.avg_rating),
        symbol: 'circle', symbolSize: 5, lineStyle: { color: KC.red, width: 1.5 }, itemStyle: { color: KC.red } }
    ]
  }, insCharts);

  // 04 三级类目两极（仅显示末两级路径，避免标签压到绘图区）
  const l3 = D.l3_worst.concat(D.l3_best);
  const l3max = Math.max.apply(null, l3.map(x => x.bad_rate));
  const shortL3 = s => s.split('/').slice(-2).join('/');
  kChart('insL3', {
    tooltip: Object.assign({}, KTOOLTIP, {
      trigger: 'axis', axisPointer: { type: 'shadow' },
      formatter: ps => {
        const full = (l3.slice().reverse()[ps[0].dataIndex] || {}).cat || ps[0].name;
        return full + '<br/>差评率 ' + kRate(ps[0].value);
      }
    }),
    grid: { left: 132, right: 68, top: 6, bottom: 22 },
    xAxis: kAxis({ axisLabel: { formatter: v => (v * 100).toFixed(0) + '%', fontSize: 10.5, color: KC.muted } }),
    yAxis: kCat(l3.map(x => shortL3(x.cat)).reverse()),
    series: [{
      type: 'bar', barWidth: '46%',
      data: l3.slice().reverse().map(x => ({
        value: x.bad_rate,
        itemStyle: {
          color: x.bad_rate === l3max ? KC.red : KC.navy2,
          borderRadius: [0, 2, 2, 0]
        }
      })),
      label: { show: true, position: 'right', distance: 5, fontSize: 9.5, color: KC.muted,
        formatter: p => kRate1(p.value) }
    }]
  }, insCharts);

  // 06 类目内部极差
  const sp = D.spread.slice().reverse();
  kChart('insSpread', {
    tooltip: Object.assign({}, KTOOLTIP, {
      trigger: 'axis', axisPointer: { type: 'shadow' },
      formatter: ps => ps[0].name + '<br/>内部极差 ' + (ps[0].value * 100).toFixed(2) + ' 个百分点'
    }),
    grid: { left: 112, right: 86, top: 8, bottom: 22 },
    xAxis: kAxis({ axisLabel: { formatter: v => (v * 100).toFixed(0) + 'pp', fontSize: 10.5, color: KC.muted } }),
    yAxis: kCat(sp.map(s => s.cat)),
    series: [{
      type: 'bar', barWidth: '55%',
      data: sp.map(s => ({
        value: s.range,
        itemStyle: { color: s.range > 0.1 ? KC.red : KC.navy2, borderRadius: [0, 2, 2, 0] }
      })),
      label: { show: true, position: 'right', distance: 5, fontSize: 9.5, color: KC.muted,
        formatter: p => (p.value * 100).toFixed(1) + 'pp' }
    }]
  }, insCharts);

  // 05 涉猎类目数
  kChart('insBreadth', {
    tooltip: Object.assign({}, KTOOLTIP, {
      trigger: 'axis', axisPointer: { type: 'shadow' },
      formatter: ps => ps[0].name + '<br/>' + Number(ps[0].value).toLocaleString() + ' 人'
    }),
    grid: { left: 58, right: 20, top: 22, bottom: 24 },
    xAxis: kCat(D.breadth.map(b => b.n === 15 ? '15 类' : b.n + ' 类')),
    yAxis: kAxis({ axisLabel: { formatter: v => (v / 10000).toFixed(0) + ' 万', fontSize: 10.5, color: KC.muted } }),
    series: [{
      type: 'bar', barWidth: '46%',
      data: D.breadth.map((b, i) => ({
        value: b.users,
        itemStyle: { color: i === 0 ? KC.navy : KC.mid, borderRadius: [2, 2, 0, 0] }
      })),
      label: { show: true, position: 'top', fontSize: 10, color: KC.muted,
        formatter: p => p.value >= 10000 ? (p.value / 10000).toFixed(1) + ' 万' : p.value.toLocaleString() + ' 人' }
    }]
  }, insCharts);

  // 01b 方面情感正负中 100% 堆叠条
  const mix = D.aspects.slice().reverse();
  kChart('insAspectMix', {
    tooltip: Object.assign({}, KTOOLTIP, {
      trigger: 'axis', axisPointer: { type: 'shadow' },
      formatter: ps => {
        const a = mix[ps[0].dataIndex];
        return '<div style="font-weight:600">' + a.aspect + ' · 提及 ' +
          Number(a.mentions).toLocaleString() + ' 次</div>' +
          '正面 ' + kRate(a.pos_pct) + '<br/>中性 ' + kRate(a.neu_pct) +
          '<br/>负面 ' + kRate(a.neg_pct);
      }
    }),
    legend: { data: ['正面', '中性', '负面'], top: 0, right: 0,
      itemWidth: 10, itemHeight: 10, textStyle: { color: KC.muted, fontSize: 10.5 } },
    grid: { left: 68, right: 24, top: 30, bottom: 22 },
    xAxis: kAxis({ min: 0, max: 1,
      axisLabel: { formatter: v => (v * 100).toFixed(0) + '%', fontSize: 10.5, color: KC.muted } }),
    yAxis: kCat(mix.map(a => a.aspect)),
    series: [
      { name: '正面', type: 'bar', stack: 'm', barWidth: '54%',
        data: mix.map(a => a.pos_pct), itemStyle: { color: KC.mid } },
      { name: '中性', type: 'bar', stack: 'm',
        data: mix.map(a => a.neu_pct), itemStyle: { color: KC.pale } },
      { name: '负面', type: 'bar', stack: 'm',
        data: mix.map(a => a.neg_pct),
        itemStyle: { color: KC.red, borderRadius: [0, 2, 2, 0] } }
    ]
  }, insCharts);

  // 08 品类 × 方面热力图
  const ca = D.cat_aspect || [];
  const caCats = [], caAsp = [], caMap = {};
  ca.forEach(x => {
    if (caCats.indexOf(x.cat) < 0) caCats.push(x.cat);
    if (caAsp.indexOf(x.aspect) < 0) caAsp.push(x.aspect);
  });
  ca.forEach(x => {
    const xi = caAsp.indexOf(x.aspect), yi = caCats.indexOf(x.cat);
    if (x.bad_rate == null) return;
    (caMap[xi] = caMap[xi] || {})[yi] = x;
  });
  const caData = [];
  caCats.forEach((cat, yi) => caAsp.forEach((asp, xi) => {
    const cell = (caMap[xi] || {})[yi];
    if (cell) caData.push([xi, yi, cell.bad_rate, cell.mentions, cell.confident]);
  }));
  // 视觉映射必须显式取第 3 位（差评率）：数据是五元组，ECharts 默认取最后一维，
  // 会落到 confident 布尔值上，导致全部格子饱和成同一个颜色（2026-12-06 修复）。
  const caMax = Math.max.apply(null, caData.map(d => d[2]).concat([0.12]));
  kChart('insHeatCA', {
    tooltip: Object.assign({}, KTOOLTIP, {
      formatter: p => {
        const v = p.value;
        return caAsp[v[0]] + ' · ' + caCats[v[1]] + '<br/>差评率 ' + kRate(v[2]) +
          '<br/>提及 ' + Number(v[3]).toLocaleString() + ' 次' +
          (v[4] ? '' : '<br/>（低置信，仅供参考）');
      }
    }),
    grid: { left: 108, right: 24, top: 10, bottom: 58 },
    xAxis: { type: 'category', data: caAsp,
      axisLabel: { fontSize: 10.5, color: KC.muted, interval: 0, rotate: 24 },
      axisLine: { lineStyle: { color: KC.line } }, axisTick: { show: false },
      splitArea: { show: false } },
    yAxis: { type: 'category', data: caCats,
      axisLabel: { fontSize: 10, color: '#4a545f', margin: 8 },
      axisLine: { lineStyle: { color: KC.line } }, axisTick: { show: false },
      splitArea: { show: false } },
    visualMap: { min: 0, max: caMax, dimension: 2, calculable: false, orient: 'horizontal',
      left: 'center', bottom: 4, itemWidth: 12, itemHeight: 110,
      text: ['高', '低'], textStyle: { color: KC.muted, fontSize: 10 },
      inRange: { color: ['#eef2f5', '#c9d6df', '#8fadc0', '#416a89', '#a83a30'] } },
    series: [{ type: 'heatmap', data: caData,
      label: { show: false },
      itemStyle: { borderColor: '#fff', borderWidth: 1 },
      emphasis: { itemStyle: { shadowBlur: 6, shadowColor: 'rgba(0,0,0,.2)' } } }]
  }, insCharts);
}

/* ---------- 洞察报告 · 论证链摘要 ----------
   四句话把「总盘 → 区分度 → 结构 → 证据」串成一条线，每句可点跳到对应区块。
   数字全部从已加载的指标数据读取，不在前端现算、不写死。 */
function initChain() {
  const host = document.getElementById('chainHost');
  if (!host) return;
  const D = window.INSIGHT_DATA, P = window.PROFILE_DATA;
  if (!D || !P) return;
  const s5 = P.rating_dist.filter(r => r.rating === 5)[0];
  const star5 = s5 ? kRate1(s5.pct) : '—';
  const good = D.category_bad.map(c => 1 - c.bad_rate);
  const gLo = kRate(Math.min.apply(null, good));
  const gHi = kRate(Math.max.apply(null, good));
  const aspect = D.aspects[0], spread = D.spread[0];
  const steps = [
    { tag: '总盘', to: 'overviewHost',
      text: '整体 5 星占 ' + star5 + '，但品类好评率挤在 ' + gLo + '–' + gHi + '，均分拉不开差距——先看总盘。' },
    { tag: '区分度', to: 'chain-aspect',
      text: '差评率才有区分度：方面级最高 ' + kRate(aspect.bad_rate) + '（' + aspect.aspect +
            '），远超品类之间的差异——必须从品类下钻到方面。' },
    { tag: '结构', to: 'chain-l3',
      text: '同一级类目内部，三级类目差评率极差达 ' + (spread.range * 100).toFixed(2) +
            ' 个百分点（' + spread.cat + '），平均值掩盖了内部差异——要看三级类目。' },
    { tag: '证据', to: 'glossaryHost',
      text: '以上每个数字来自指标表，每条结论挂评论编号，点编号可翻回原文——口径与证据都能核对。' },
  ];
  host.innerHTML =
    '<div class="chain-card">' +
      '<div class="chain-title">论证链 · 从总盘到证据</div>' +
      '<p class="chain-note">按顺序读这四句，就是本页的分析逻辑；点任一句跳到对应区块。</p>' +
      '<div class="chain-steps">' +
        steps.map((s, i) =>
          '<button class="chain-step" data-to="' + s.to + '">' +
            '<span class="chain-no">' + (i + 1) + '</span>' +
            '<span class="chain-tag">' + s.tag + '</span>' +
            '<span class="chain-text">' + s.text + '</span>' +
          '</button>'
        ).join('') +
      '</div>' +
    '</div>';
  host.querySelectorAll('.chain-step').forEach(btn => {
    btn.addEventListener('click', function () {
      const t = document.getElementById(this.getAttribute('data-to'));
      if (t) t.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
  });
}

/* ---------- 时间趋势：逐年评分量与差评率 ----------
   数据取自 year_metrics；早期年份样本量过低，标浅色并提示仅供参考。 */
function initYearTrend() {
  const host = document.getElementById('yearHost');
  if (!host) return;
  const D = window.INSIGHT_DATA;
  const Y = (D && D.year_trend) || [];
  if (!Y.length) return;
  const limit = D.year_low_sample_limit || 5000;
  host.innerHTML =
    '<div class="section-head"><h2>时间趋势</h2>' +
      '<span class="section-meta">2000–2014 · 逐年评分量与差评率 · 主数据实测</span></div>' +
    '<p class="section-note">评论量在 2008 年后快速增长；评分量低于 ' + limit.toLocaleString() +
      ' 条的早期年份标浅色，<b>样本量过低，仅供参考</b>，不据此判断口碑走向。差评率分母只含正面+负面，3 星中性不计入。</p>' +
    '<div class="report-card wide"><div class="card-head"><h3>逐年评分量与差评率</h3>' +
      '<span class="src-flag">year_metrics · 主数据实测</span></div>' +
      '<div id="yearChart" class="report-chart tall"></div></div>' +
    '<div class="report-card wide" style="margin-top:14px"><div class="card-head">' +
      '<h3>品类 × 年份差评率热力矩阵</h3>' +
      '<span class="src-flag">year_metrics · 161 组合 · 主数据实测</span></div>' +
      '<p class="finding">一格 = 某品类在某年的差评率。早期年份各品类样本普遍不足，' +
      '样本量过低的格子（评分量 &lt; ' + limit.toLocaleString() + '）标浅色、仅作结构参考，' +
      '<b>不据此判断某品类口碑随时间改善或恶化</b>。</p>' +
      '<div id="yearHeatCY" class="report-chart heat"></div></div>';
  kChart('yearChart', {
    tooltip: Object.assign({}, KTOOLTIP, {
      trigger: 'axis', axisPointer: { type: 'cross' },
      formatter: ps => {
        const r = Y[ps[0].dataIndex];
        return r.year + ' 年<br/>评分 ' + Number(r.total).toLocaleString() + ' 条' +
          (r.low_sample ? '（样本量过低，仅供参考）' : '') +
          '<br/>差评率 ' + (r.bad_rate == null ? '—' : kRate(r.bad_rate));
      }
    }),
    legend: { data: ['评分量', '差评率'], top: 0, right: 0, itemWidth: 10, itemHeight: 10,
      textStyle: { color: KC.muted, fontSize: 11 } },
    grid: { left: 62, right: 56, top: 30, bottom: 26 },
    xAxis: kCat(Y.map(r => String(r.year))),
    yAxis: [
      kAxis({ axisLabel: { formatter: v => (v / 10000).toFixed(0) + ' 万', fontSize: 10.5, color: KC.muted } }),
      kAxis({ min: 0, max: 0.35,
        axisLabel: { formatter: v => (v * 100).toFixed(0) + '%', fontSize: 10.5, color: KC.muted },
        splitLine: { show: false } })
    ],
    series: [
      { name: '评分量', type: 'bar', barWidth: '46%',
        data: Y.map(r => ({ value: r.total,
          itemStyle: { color: r.low_sample ? KC.pale : KC.mid, borderRadius: [2, 2, 0, 0] } })) },
      { name: '差评率', type: 'line', yAxisIndex: 1, data: Y.map(r => r.bad_rate),
        connectNulls: true, symbol: 'circle', symbolSize: 4,
        lineStyle: { color: KC.red, width: 1.5 }, itemStyle: { color: KC.red } }
    ]
  }, ovCharts);

  // 品类 × 年份热力矩阵
  const CY = D.cat_year || [];
  const cyCats = [], cyYears = [], cyMap = {};
  CY.forEach(x => {
    if (cyCats.indexOf(x.cat) < 0) cyCats.push(x.cat);
    if (cyYears.indexOf(x.year) < 0) cyYears.push(x.year);
  });
  cyYears.sort((a, b) => a - b);
  CY.forEach(x => {
    const xi = cyYears.indexOf(x.year), yi = cyCats.indexOf(x.cat);
    if (x.bad_rate == null) return;
    (cyMap[xi] = cyMap[xi] || {})[yi] = x;
  });
  const cyData = [];
  cyCats.forEach((cat, yi) => cyYears.forEach((yr, xi) => {
    const cell = (cyMap[xi] || {})[yi];
    if (cell) cyData.push([xi, yi, cell.bad_rate, cell.total, cell.low_sample]);
  }));
  // 同上：显式指定映射维度为差评率（第 3 位），否则会落到 low_sample 布尔值上。
  const cyMax = Math.max.apply(null, cyData.map(d => d[2]).concat([0.12]));
  kChart('yearHeatCY', {
    tooltip: Object.assign({}, KTOOLTIP, {
      formatter: p => {
        const v = p.value;
        return v[0] + ' → ' + cyCats[v[1]] + '<br/>差评率 ' + kRate(v[2]) +
          '<br/>评分 ' + Number(v[3]).toLocaleString() + ' 条' +
          (v[4] ? '（样本量过低，仅供参考）' : '');
      }
    }),
    grid: { left: 108, right: 24, top: 10, bottom: 58 },
    xAxis: { type: 'category', data: cyYears.map(String),
      axisLabel: { fontSize: 10, color: KC.muted, interval: 1 },
      axisLine: { lineStyle: { color: KC.line } }, axisTick: { show: false } },
    yAxis: { type: 'category', data: cyCats,
      axisLabel: { fontSize: 10, color: '#4a545f', margin: 8 },
      axisLine: { lineStyle: { color: KC.line } }, axisTick: { show: false } },
    visualMap: { min: 0, max: cyMax, dimension: 2, calculable: false, orient: 'horizontal',
      left: 'center', bottom: 4, itemWidth: 12, itemHeight: 110,
      text: ['差评高', '差评低'], textStyle: { color: KC.muted, fontSize: 10 },
      inRange: { color: ['#eef2f5', '#c9d6df', '#8fadc0', '#416a89', '#a83a30'] } },
    series: [{ type: 'heatmap', data: cyData,
      label: { show: false },
      itemStyle: { borderColor: '#fff', borderWidth: 1 },
      emphasis: { itemStyle: { shadowBlur: 6, shadowColor: 'rgba(0,0,0,.2)' } } }]
  }, ovCharts);
}

/* ============================================================
   结论层：结论呈现（三段式 / 强弱分级 / 对照 / 联动）+ 结论数量
   全部读 window.INSIGHT_DATA 已返回字段，前端只做展示与链接，不造数字。
   ============================================================ */
function jumpTo(id) {
  const t = document.getElementById(id);
  if (t) t.scrollIntoView({ behavior: 'smooth', block: 'start' });
}
/* 强弱分级：以样本量为唯一依据，阈值与指标表 confident 标记一致（提及≥5 可比较），
   再按量级分强/中/弱；只描述"样本是否充足"，不改变任何差评率口径。 */
function gradeOf(n) {
  if (n == null) return { cls: 'weak', label: '样本未知' };
  if (n >= 10000) return { cls: 'strong', label: '样本充足 · 强' };
  if (n >= 1000) return { cls: 'mid', label: '样本中等 · 中' };
  if (n >= 5) return { cls: 'weak', label: '样本偏少 · 弱' };
  return { cls: 'weak', label: '样本量过低 · 仅供参考' };
}
function gradeTag(n) {
  const g = gradeOf(n);
  return '<span class="cc-grade ' + g.cls + '">' + g.label + '</span>';
}
/* 对照文案：与全站均值 / 同品类均值的百分点差，正负用语义色。
   diff 单位已是百分点（数值来自指标表现算，前端只做差与符号）。 */
function diffText(label, base, cur) {
  if (base == null || cur == null) return '';
  const d = (cur - base) * 100;
  const dir = d >= 0 ? 'up' : 'down';
  return '<span class="kv">' + label + ' <b>' + kRate(base) + '</b> · 本项 ' +
    '<b>' + kRate(cur) + '</b>（<span class="' + dir + '">' +
    (d >= 0 ? '+' : '') + d.toFixed(2) + 'pp</span>）</span>';
}
/* 一条三段式结论：结论 / 依据 / 建议 + 强弱 + 对照 + 联动 */
function conclCard(o) {
  return '<article class="concl-card' + (o.wide ? ' wide' : '') + '"' +
      (o.id ? ' id="' + o.id + '"' : '') + '>' +
    '<div class="cc-head"><div class="cc-title"><span class="no">' + o.no + '</span>' +
      o.title + '</div>' +
      (o.tag ? '<span class="cc-grade ' + (o.tagCls || 'mid') + '">' + o.tag + '</span>'
             : gradeTag(o.n)) + '</div>' +
    '<div class="cc-row"><span class="cc-tag claim">结论</span>' +
      '<div class="cc-body">' + o.claim + '</div></div>' +
    '<div class="cc-row"><span class="cc-tag">依据</span>' +
      '<div class="cc-body">' + o.basis + '</div></div>' +
    '<div class="cc-row"><span class="cc-tag advice">建议</span>' +
      '<div class="cc-body">' + o.advice + '</div></div>' +
    (o.refs ? '<div class="cc-ref">' + o.refs.join('') + '</div>' : '') +
    (o.links ? '<div class="cc-links">' + o.links.join('') + '</div>' : '') +
    '</article>';
}
/* 结论证据链接：点开抽屉看该组原文（group 抽屉一次列出同组全部编号） */
function eviLinks(evi, group, label) {
  if (!evi || !evi.length) return '';
  return '<button class="cc-link-inline" onclick="showEvidenceGroup(\'' + group +
    '\')">' + label + '（' + evi.length + ' 条）</button>';
}

function initConclusions() {
  const host = document.getElementById('conclusionHost');
  const D = window.INSIGHT_DATA;
  if (!host || !D) return;

  const site = D.site_bad_rate;            // 全站差评率（指标表现算）
  const catMean = D.cat_mean || {};        // 同品类各方面均值
  const cards = [];

  // 01 方面 Top / Bottom（结论数量层·2）
  const aTop = D.aspects[0], aBot = D.aspects[D.aspects.length - 1];
  cards.push(conclCard({
    no: 'C1', id: 'conc-aspect',
    title: '方面 Top / Bottom：服务售后是唯一高差评方面',
    n: aTop.mentions,
    claim: '八个方面中，<b>' + esc(aTop.aspect) + '差评率 ' + kRate(aTop.bad_rate) +
      '</b>，是唯一超过 20% 的方面；最低为 <b>' + esc(aBot.aspect) + ' ' + kRate(aBot.bad_rate) +
      '</b>，首尾相差 ' + ((aTop.bad_rate - aBot.bad_rate) * 100).toFixed(2) + ' 个百分点。',
    basis: '来源 aspect_l1_metrics；服务售后提及 <b>' + num(aTop.mentions) +
      '</b> 次，负面 <b>' + num(aTop.negative) + '</b> 条；样本充足标记由提及量判定。',
    advice: '把服务售后列为独立整改对象，不要用八方面平均差评率掩盖它；按品类拆到「手机/数码」等重灾区。',
    refs: [diffText('全站均值', site, aTop.bad_rate)],
    links: ['<button class="cc-link-inline" onclick="jumpTo(\'chain-aspect\')">看八方面图 →</button>',
            eviLinks((D.evidence || {}).service, 'service', '查看服务售后原文')],
  }));

  // 02 同品类对照 + 品类×方面交叉 Top1（结论呈现层·3 同品类均值参照）
  const worstCell = (D.cat_aspect || []).filter(x => x.bad_rate != null && x.confident)
    .sort((x, y) => y.bad_rate - x.bad_rate)[0];
  if (worstCell) {
    const base = catMean[worstCell.cat];
    cards.push(conclCard({
      no: 'C2', id: 'conc-cross',
      title: '同品类对照：手机/数码的服务售后显著偏离品类均值',
      n: worstCell.mentions,
      claim: '<b>' + esc(worstCell.cat) + ' · ' + esc(worstCell.aspect) + '差评率 ' +
        kRate(worstCell.bad_rate) + '</b>，为 120 个品类×方面组合最高；该品类八方面均值仅 <b>' +
        (base == null ? '—' : kRate(base)) + '</b>，说明问题集中在单一环节而非全品类。',
      basis: '来源 aspect_l1_metrics；该组合提及 <b>' + num(worstCell.mentions) +
        '</b> 次，confident = true（可比较）；对照均值为该品类八方面等权平均。',
      advice: '优先排查该品类的售后流程（退换货、响应时效），而不是笼统降低整体差评率。',
      refs: [diffText('全站均值', site, worstCell.bad_rate),
             diffText('同品类均值', base, worstCell.bad_rate)],
      links: ['<button class="cc-link-inline" onclick="jumpTo(\'insHeatCA\')">看品类×方面热力图 →</button>'],
    }));
  }

  // 03 时间趋势结论（结论数量层·1）
  // 方向由数据决定：delta > 0 为上升，< 0 为下降，标题与措辞随符号走，不预设「改善」。
  const yt = (D.year_trend || []).filter(y => !y.low_sample && y.bad_rate != null);
  if (yt.length >= 2) {
    const first = yt[0], last = yt[yt.length - 1];
    const delta = (last.bad_rate - first.bad_rate) * 100;
    const verb = delta >= 0 ? '升至' : '降至';
    const arrow = delta >= 0 ? '上升 +' : '下降 ';
    const trendWord = delta > 0.5 ? '小幅上升' : (delta < -0.5 ? '小幅回落' : '基本持平');
    cards.push(conclCard({
      no: 'C3', id: 'conc-trend',
      title: '时间趋势：评论量放大后差评率' + trendWord,
      n: last.total,
      claim: '全站差评率由 <b>' + first.year + ' 年 ' + kRate(first.bad_rate) + '</b> ' + verb + ' <b>' +
        last.year + ' 年 ' + kRate(last.bad_rate) + '</b>，' + arrow + delta.toFixed(2) +
        ' 个百分点；同期年评分量增至 ' + num(last.total) + ' 条。',
      basis: '来源 year_metrics；仅取评分量 ≥ ' + (D.year_low_sample_limit || 5000).toLocaleString() +
        ' 的充足年份，早期样本量过低年份不参与趋势判断。',
      advice: delta >= 0
        ? '该区间差评率未随有效样本量增加而下降；2000–2005 年样本量过低，不用于趋势判断。'
        : '该区间差评率有所下降；2000–2005 年样本量过低，不用于趋势判断。',
      refs: [diffText('全站均值', site, last.bad_rate)],
      links: ['<button class="cc-link-inline" onclick="jumpTo(\'yearChart\')">看逐年趋势图 →</button>'],
    }));
  }

  // 04 三级类目两极（长尾 / 细分结论）
  const lw = D.l3_worst[0], lb = D.l3_best[0];
  cards.push(conclCard({
    no: 'C4',
    title: '细分两极：投资理财差评率最高，进口巧克力最低',
    n: lw.total,
    claim: '<b>' + esc(lw.cat) + ' ' + kRate(lw.bad_rate) + '</b>（' + num(lw.total) +
      ' 条）最高；<b>' + esc(lb.cat) + ' ' + kRate(lb.bad_rate) + '</b> 最低。入榜门槛每类 ≥ ' +
      D.l3_threshold.toLocaleString() + ' 条，共 ' + D.l3_count + ' 个三级类目纳入。',
    basis: '来源 category_l3_metrics；展示达到门槛的最高与最低值，各条目同时显示样本量，样本量过低的类目不纳入。',
    advice: '三级类目用于定位具体核查对象；一级类目均值可能掩盖类目内差异。',
    refs: [diffText('全站均值', site, lw.bad_rate)],
    links: ['<button class="cc-link-inline" onclick="jumpTo(\'insL3\')">看细分两极图 →</button>',
            eviLinks((D.evidence || {}).finance, 'finance', '查看投资理财原文')],
  }));

  // 05 数据可信度结论（结论数量层·6）
  const cov = D.coverage || [];
  const compPct = D.products_total ? D.comparable / D.products_total : 0;
  cards.push(conclCard({
    no: 'C5', id: 'conc-cred',
    title: '数据可信度：样本量门槛与覆盖边界',
    n: D.comparable,
    claim: '带文字评论占比最低 <b>' + (cov[0] ? kRate(cov[0].pct) : '—') + '</b>（' +
      esc(cov[0] ? cov[0].cat : '—') + '），最高 <b>' + (cov[1] ? kRate(cov[1].pct) : '—') +
      '</b>；仅 <b>' + (compPct * 100).toFixed(2) + '%</b> 商品（' + num(D.comparable) + '/' +
      num(D.products_total) + '）达到可比较门槛。',
    basis: '来源 category_l1_metrics（with_comment 占比）+ product_rank_metrics（sample_ok）；方面结论在不同品类样本量差异大。',
    advice: '低文字覆盖品类的方面结论标注"样本有限"；商品口碑只引用可信榜，不引用单条商品。',
    links: ['<button class="cc-link-inline" onclick="jumpTo(\'chain-cred\')">看数据质量说明 →</button>'],
  }));

  // 06 论证链联动回看（结论呈现层·4，链在上方，反向可跳回）
  cards.push(conclCard({
    no: 'C6',
    title: '论证链回看：从结论回到指标与证据',
    n: null,
    tag: '方法说明 · 不做样本分级',
    tagCls: 'mid',
    claim: '每条结论都可顺着「总盘 → 区分度 → 结构 → 证据」回看：数字来自指标表，观点挂评论编号，两者共用同一批数据。',
    basis: '论证链四步与下方六条结论一一对应；点击任一步或结论里的跳转链接即可定位。',
    advice: '阅读时可按总览、方面差异、类目结构与评论证据的顺序核对；需要检查某个数字时，通过结论中的链接回到对应图表与原文。',
    links: ['<button class="cc-link-inline" onclick="jumpTo(\'chainHost\')">回到论证链 →</button>',
            '<button class="cc-link-inline" onclick="jumpTo(\'glossaryHost\')">看口径与证据 →</button>'],
  }));

  // 拼装：结论清单 + 四象限 + Top5
  const top5 = (D.cat_aspect || []).filter(x => x.bad_rate != null && x.confident)
    .sort((x, y) => y.bad_rate - x.bad_rate).slice(0, 5);
  const rows = top5.map((x, i) =>
    '<tr><td class="num">' + (i + 1) + '</td><td>' + esc(x.cat) + '</td><td>' + esc(x.aspect) +
    '</td><td class="num">' + kRate(x.bad_rate) + '</td><td class="num">' + num(x.mentions) +
    '</td><td>' + gradeTag(x.mentions) + '</td></tr>').join('');

  host.innerHTML =
    '<div class="section-head"><h2>结论与决策</h2>' +
      '<span class="section-meta">结论 / 依据 / 建议 · 样本状态 · 全站与同品类对照 · 点击可回查</span></div>' +
    '<p class="section-note">下列结论全部来自已展示的指标表，每条按「结论 / 依据 / 建议」三段呈现；' +
      '样本状态只按样本量划分，不改变差评率口径；对照的百分点差由接口返回的指标值计算，前端仅做差值与符号处理。</p>' +
    '<div class="concl-list">' + cards.join('') + '</div>' +

    '<div class="report-card wide" style="margin-bottom:14px"><div class="card-head">' +
      '<h3><span class="no">Q1</span>改进优先级四象限（差评率 × 提及量）</h3>' +
      '<span class="src-flag">aspect_l1_metrics · 120 组合 · [数据源实测]</span></div>' +
      '<p class="finding">横轴为该品类该方面的提及量（对数刻度），纵轴为差评率；' +
      '虚线为全站均值差评率与提及量中位数。右上象限＝<b>差评率与提及量均较高，建议优先核查</b>。</p>' +
      '<div id="quadChart" class="report-chart tall quad-wrap"></div>' +
      '<p class="quad-hint">读法：<b>右上</b>提及量与差评率均高，优先核查；<b>左上</b>差评率高但提及量少，抽样核查；' +
      '<b>右下</b>提及量多但差评率低，持续观察；<b>左下</b>两项均低，暂不列为优先核查。低置信组合已排除。</p></div>' +

    '<div class="report-card wide"><div class="card-head">' +
      '<h3><span class="no">Q2</span>品类 × 方面交叉 Top5（高差评优先）</h3>' +
      '<span class="src-flag">aspect_l1_metrics · 120 组合</span></div>' +
      '<p class="top5-note">按差评率降序，仅展示 confident = true 的可比较组合；每行同时显示样本状态，样本量过低的组合不参与排名。</p>' +
      '<div class="table-wrap"><table class="data-table"><thead><tr>' +
      '<th class="num">序</th><th>品类</th><th>方面</th><th class="num">差评率</th>' +
      '<th class="num">提及次数</th><th>样本强弱</th></tr></thead><tbody>' +
      rows + '</tbody></table></div></div>';

  // 四象限散点：x=提及量(log)，y=差评率，分割线=全站均值/提及量中位数
  const pts = (D.cat_aspect || []).filter(x => x.bad_rate != null && x.confident)
    .map(x => [x.mentions, x.bad_rate, x.cat, x.aspect]);
  const mid = D.quad_mid;
  kChart('quadChart', {
    tooltip: Object.assign({}, KTOOLTIP, {
      formatter: p => {
        const v = p.value;
        return esc(v[2]) + ' · ' + esc(v[3]) + '<br/>差评率 ' + kRate(v[1]) +
          '<br/>提及 ' + num(v[0]) + ' 次';
      }
    }),
    grid: { left: 62, right: 26, top: 16, bottom: 44 },
    xAxis: Object.assign(kAxis({
      type: 'log', name: '提及量（对数）', nameLocation: 'middle', nameGap: 26,
      nameTextStyle: { color: KC.muted, fontSize: 10 },
      axisLabel: { formatter: v => v >= 10000 ? (v / 10000) + '万' : String(v), fontSize: 10, color: KC.muted }
    })),
    yAxis: kAxis({ min: 0, max: 0.4, axisLabel: { formatter: v => (v * 100).toFixed(0) + '%', fontSize: 10, color: KC.muted } }),
    series: [{
      type: 'scatter', data: pts, symbolSize: 7,
      itemStyle: {
        color: p => (p.value[1] >= site && p.value[0] >= mid) ? KC.red
                  : (p.value[1] >= site ? '#c98a3c' : KC.mid),
        opacity: 0.78
      },
      markLine: {
        silent: true, symbol: 'none',
        lineStyle: { color: KC.muted, type: 'dashed', width: 1 },
        label: { fontSize: 10, color: KC.muted, formatter: p => p.name },
        data: [
          { yAxis: site, name: '全站均值 ' + kRate(site) },
          { xAxis: mid, name: '中位提及 ' + num(mid) }
        ]
      }
    }]
  }, insCharts);
}

/* ---------- 方法与证据 · 指标口径说明 ----------
   自定义量在这里给定义，需要时可展开，不占主视觉。 */
function initGlossary() {
  const host = document.getElementById('glossaryHost');
  if (!host) return;
  const D = window.INSIGHT_DATA;
  if (!D) return;
  const evi = D.evidence || {};
  const limit = (D.year_low_sample_limit || 5000).toLocaleString();
  const card = (k, v) =>
    '<div class="gloss-item"><div class="gloss-k">' + k + '</div>' +
    '<div class="gloss-v">' + v + '</div></div>';
  host.innerHTML =
    '<div class="section-head"><h2>方法与证据</h2>' +
      '<span class="section-meta">每个数字来自指标表 · 每条结论可回查</span></div>' +
    '<div class="report-card wide"><div class="card-head"><h3>结论是怎么划分出来的</h3>' +
      '<span class="src-flag">固定口径 · 全页一致</span></div>' +
      '<ul class="ds-list">' +
        '<li><b>态度：正面 / 负面 / 中性</b>——按星级派生，4–5 星算正面、1–2 星算负面、3 星中性单列；' +
          '好评率 = 正面 ÷（正面 + 负面），中性不进分母。不训练分类器，同一批数据跑两次结果相同。</li>' +
        '<li><b>方面：固定 8 类</b>——价格性价比、质量做工、物流配送、服务售后、外观包装、使用体验、尺寸规格、功能性能。' +
          '用关键词词典从评论文本里识别，一条评论可命中多个方面、各记一次；' +
          '方面差评率的分母是「提到该方面的评论」，不是该类目全部评论。</li>' +
        '<li><b>层级：一级 → 二级 → 三级类目</b>——按数据集自带的类目链拆分；三级类目存在重名，按三级查必须带上级。' +
          '商品按数据集原始条目，不合并同款。</li>' +
        '<li><b>什么才进统计</b>——同一商品下文字完全相同的评论只留一条（删一条记一条原因）；' +
          '只有星级、没有文字的评论保留，但不进文字检索；方面提及不足 5 次不参与排名；' +
          '商品口碑榜要求有文字评论 ≥ 30 条，差评榜要求评分 ≥ 50 条，降低样本量过低造成的排名失真。</li>' +
      '</ul></div>' +
    '<div class="report-card wide"><div class="card-head"><h3>证据链示例</h3>' +
      '<span class="src-flag">review_index.db · 问答实测</span></div>' +
      '<p class="finding">下列编号来自真实评论库，点击即在抽屉展开原文；编号格式为「数据集:分片:行号」，可逐条定位。</p>' +
      '<div class="evi-row"><span class="lbl">服务售后</span>' +
        (evi.service || []).slice(0, 3).map(e =>
          '<span class="evi-chip" onclick="showEvidence(\'' + esc(e.source_id) + '\')">' +
          esc(e.source_id) + '</span>').join('') + '</div>' +
      '<div class="evi-row"><span class="lbl">标注噪音</span>' +
        (evi.quality || []).map(e =>
          '<span class="evi-chip" onclick="showEvidence(\'' + esc(e.source_id) + '\')">' +
          esc(e.source_id) + '</span>').join('') + '</div>' +
    '</div>' +
    '<details class="gloss-box"><summary>指标口径说明（自定义量定义，点击展开）</summary>' +
      '<div class="gloss-grid">' +
        card('差评率', '1 星 + 2 星评分数 ÷（正面 + 负面评分数），3 星中性不进分母。不用均分，因为 5 星高度集中、均分区分度低。') +
        card('方面差评率', '该方面负面提及数 ÷（该方面正面提及数 + 负面提及数）。分母是提及该方面的评论，不是该品类全部评论；该指标表示相关评论中的负面占比。') +
        card('置信度标记', '提及数 < 5 的方面不参与排名，标为低置信。阈值 5 是经验值：样本量过小时比率波动较大，可能出现 0% 或 100% 的极端结果。') +
        card('Wilson 下界', '商品口碑榜的排序指标，不是原始好评率。Wilson 下界同时考虑好评率与样本量；样本量越小，下界通常越低，用于降低低样本商品因 100% 好评而进入前列的影响。') +
        card('样本量过低年份', '年份评分量 < ' + limit + ' 条标浅色、仅供参考。2000 年仅 18 条，不据此判断口碑随时间改善。') +
        card('三级类目离散度', '同一级类目下，各三级类目差评率的最大值与最小值之差（极差）。仅纳入评论量 ≥ 5000 的三级类目，降低样本量过低对极差的影响。') +
      '</div>' +
    '</details>';
}

/* 主导航：数据看板 / 洞察报告。
   图表在用户切到报告页时才初始化——隐藏容器宽度为 0，提前绘制会得到 0 宽高。 */
let activeTab = 'workbench', insightsReady = false;
function switchTab(name) {
  if (name !== 'workbench' && name !== 'insight') return;
  activeTab = name;
  document.querySelectorAll('.tab-panel').forEach(p => p.classList.toggle('active', p.id === 'panel-' + name));
  document.querySelectorAll('.tab-btn').forEach(b => {
    const on = b.id === 'tabBtn-' + name;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  if (name === 'insight') {
    if (!insightsReady) {
      // 画像 / 洞察接口按首屏之后异步加载，数据未到时先占位，等 __dashReady 后再重绘
      if (!window.INSIGHT_DATA || !window.PROFILE_DATA) {
        const o = document.getElementById('overviewHost');
        const i = document.getElementById('insightHost');
        if (o) o.innerHTML = '<div class="empty">画像与洞察数据加载中，请稍候…</div>';
        if (i) i.innerHTML = '';
        return;
      }
      // 叙事顺序：论证链 → 总盘 → 区分度/结构发现 → 方法与证据。
      // 每段开头是一句结论，用户顺着读就是在走一遍分析逻辑。
      initChain();
      initOverview();
      initYearTrend();
      initInsights();
      initConclusions();
      initGlossary();
      insightsReady = true;
    } else {
      ovCharts.concat(insCharts).forEach(c => c.resize());
    }
  } else if (typeof catChart !== 'undefined' && catChart) {
    catChart.resize();
  }
}

/* 看板「这批数据是什么」入口：切到洞察报告并滚到数据概览卡。
   数据未加载时先切页，等 __dashReady 补渲染后仍停在该区块。 */
function openDataNote() {
  if (activeTab !== 'insight') switchTab('insight');
  const to = () => { const el = document.getElementById('overviewHost'); if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' }); };
  if (window.INSIGHT_DATA && window.PROFILE_DATA && insightsReady) { to(); return; }
  setTimeout(to, 400);
  setTimeout(to, 1200);
}
(function () {
  window.addEventListener('aux-ready', function () {
    if (activeTab === 'insight' && !insightsReady) switchTab('insight');
  });
  window.addEventListener('load', function () {
    Promise.resolve(window.__dashReady).then(function () {
      setTimeout(function () {
        initVerdict();
        // 用户若在数据到达前已切到报告页，这里补一次渲染
        if (activeTab === 'insight' && !insightsReady) switchTab('insight');
        if (location.hash === '#insight') switchTab('insight');
      }, 0);
    });
    window.addEventListener('resize', function () {
      ovCharts.concat(insCharts).forEach(c => c.resize());
    });
  });
})();
"""


if __name__ == "__main__":
    main()
