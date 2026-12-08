/* 页面交互
   页面只保留实时模式：图表、原文与问答均通过后端接口从指标库 / 评论库现取。
   前端不内置演示快照，也不自行计算口径。 */
'use strict';

const $ = id => document.getElementById(id);
let state = { cat: null, aspect: null, stage: 'cat', role: 'consumer',
              askedCat: null, askedAspect: null };
let catChart = null;
let evidenceCount = 0;

/* 身份契约（薄版，与后端 ROLE_CONFIG 对齐）：一处定义三类身份的可问范围、示例问题、
   回答脚注与常驻说明。只改变「怎么问、怎么答、免责怎么写」，不改变指标数据与检索。
   2026-12-06 增加「阅读引导层」：lead 是一进门的一句话定位，hint 是建议下钻路径，
   steps 是步骤导航里给该身份标出的推荐步骤——都只影响导航与措辞，不碰任何数字。 */
const ROLE_CONTRACT = {
  consumer: {
    label: '消费者',
    scope: '买不买 / 避坑',
    foot: '（仅基于公开评论数据，不构成购买建议）',
    note: '身份只改变问答的回答方式与可推断边界，不改变指标数据',
    lead: '挑商品：先找差评少的款，再点开原话确认大家踩的是什么坑。',
    hint: '建议路径：04 商品排名 → 03 评论原文。先看哪款口碑稳，再看差评具体骂什么。',
    steps: ['product', 'evidence'],
    answerOrder: 'evidence_first',
    read: '先看原话，再看整体比例：比例说明面上有多大，原话说明具体踩了什么坑。',
    samples: ['手机/数码的差评集中在哪些方面', '服务售后的差评原文', '各一级类目的差评率排名'],
  },
  merchant: {
    label: '商家 / 运营',
    scope: '怎么改 / 进什么货',
    foot: '（本数据仅反映评论，选品请结合销量与价格信息）',
    note: '身份只改变问答的回答方式与可推断边界，不改变指标数据',
    lead: '看经营：先定位哪个类目口碑偏弱，再看买家最在意哪几个方面。',
    hint: '建议路径：01 品类概览 → 02 方面结构。先找问题集中的类目，再定位该改哪个环节。',
    steps: ['cat', 'aspect'],
    answerOrder: 'metrics_first',
    read: '先看指标与分母：提及次数是该方面的样本量，95% 区间是估计的波动范围；再看原话定位具体环节。',
    samples: ['手机/数码的差评集中在哪些方面', '各一级类目的差评率排名', '各一级类目的差评集中在哪些方面'],
  },
  manufacturer: {
    label: '厂家 / 产品',
    scope: '产品哪里有问题',
    foot: '（以下为评论描述性线索，非因果归因）',
    note: '身份只改变问答的回答方式与可推断边界，不改变指标数据',
    lead: '改产品：先按方面看被吐槽最多的点，再逐条对照差评原话。',
    hint: '建议路径：02 方面结构 → 03 评论原文。先看哪方面失分，再回到原话找具体问题描述。',
    steps: ['aspect', 'evidence'],
    answerOrder: 'metrics_first',
    read: '先按方面指标定位环节，再逐条读原话；评论是线索，不能直接证明因果。',
    samples: ['服务售后的差评原文', '手机/数码的差评集中在哪些方面', '尺寸规格的差评原文'],
  },
};
const VALID_ROLES = Object.keys(ROLE_CONTRACT);

/* 阅读引导层：只写文案和 CSS 标记，不触发取数、不切检索、不改默认筛选 */
function applyRoleView(role) {
  const cfg = ROLE_CONTRACT[role] || ROLE_CONTRACT.consumer;
  const chip = $('roleChip');
  if (chip) chip.textContent = cfg.label + '视角 ▾';
  const lead = $('roleLead');
  if (lead) lead.textContent = cfg.lead;
  const hint = $('roleHint');
  if (hint) hint.textContent = cfg.hint;
  const q = $('question');
  if (q) q.placeholder = '输入问题，例如：' + cfg.samples[0];
  document.querySelectorAll('.step-btn').forEach(b =>
    b.classList.toggle('recommended', (cfg.steps || []).indexOf(b.dataset.stage) >= 0));
}

/* 首次进入的身份选择：可跳过、可随时从顶栏重新打开，选择只写本地偏好 */
function renderRoleGate() {
  const host = $('roleGateList');
  if (!host) return;
  host.innerHTML = VALID_ROLES.map(r => {
    const c = ROLE_CONTRACT[r];
    return '<button type="button" class="role-gate-item" onclick="chooseRole(\'' + r + '\')">' +
      '<strong>' + esc(c.label) + '</strong>' +
      '<span class="gate-scope">' + esc(c.scope) + '</span>' +
      '<span class="gate-lead">' + esc(c.lead) + '</span></button>';
  }).join('');
}
let gateLastFocus = null;
function openRoleGate() {
  const g = $('roleGate');
  if (!g) return;
  gateLastFocus = document.activeElement;
  g.style.display = 'flex';
  // 先聚焦对话框本身：读屏会念标题与说明，也不会让第一个身份看起来像已选中
  const card = g.querySelector('.role-gate-card');
  if (card) card.focus({ preventScroll: true });
}
function closeRoleGate(restoreFocus) {
  const g = $('roleGate');
  if (!g) return;
  g.style.display = 'none';
  const target = gateLastFocus && gateLastFocus !== document.body ? gateLastFocus : $('roleChip');
  if (restoreFocus && target && target.focus) {
    target.focus({ preventScroll: true });
  }
  gateLastFocus = null;
}
function markRoleChosen(v) { try { localStorage.setItem('ri_role_chosen', v); } catch (e) {} }
function skipRoleGate() { markRoleChosen('skip'); closeRoleGate(true); }
function chooseRole(role) {
  if (!VALID_ROLES.includes(role)) return;
  setRole(role);
  closeRoleGate(true);
}
/* 顶栏高度随窄屏换行变化：吸顶导航与锚点用同一个变量，避免盖住标题 */
function syncHeaderOffset() {
  const header = document.querySelector('.app-header');
  if (header) {
    document.documentElement.style.setProperty(
      '--header-h', Math.round(header.getBoundingClientRect().height) + 'px');
  }
}
function initRoleGate() {
  renderRoleGate();
  let chosen = null;
  try { chosen = localStorage.getItem('ri_role_chosen'); } catch (e) {}
  if (!chosen) openRoleGate();

  const gate = $('roleGate');
  if (gate) {
    // 点遮罩等于跳过：不把「点空白」当成某个具体身份
    gate.addEventListener('click', e => { if (e.target === gate) skipRoleGate(); });
    gate.addEventListener('keydown', e => {
      if (e.key === 'Escape') { e.preventDefault(); skipRoleGate(); return; }
      if (e.key !== 'Tab') return;
      const items = Array.from(gate.querySelectorAll('button:not([disabled])'))
        .filter(el => el.offsetParent !== null);
      if (!items.length) return;
      const first = items[0], last = items[items.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    });
  }
  syncHeaderOffset();
  window.addEventListener('resize', syncHeaderOffset);
}

function setRole(role) {
  if (!VALID_ROLES.includes(role)) return;
  state.role = role;
  try { localStorage.setItem('ri_role', role); } catch (e) {}
  markRoleChosen(role);   // 从右侧页签切换也算「已选过」，刷新后不再弹首次浮层
  renderRoleBar();
  renderQuick();
  applyRoleView(role);
}

function renderRoleBar() {
  const tabs = $('roleTabs');
  if (tabs) {
    tabs.innerHTML = VALID_ROLES.map(r =>
      `<button type="button" class="role-tab ${r === state.role ? 'active' : ''}" ` +
      `data-role="${r}" role="tab" aria-selected="${r === state.role}" ` +
      `onclick="setRole('${r}')">${esc(ROLE_CONTRACT[r].label)}</button>`).join('');
  }
  const scope = $('roleScope');
  if (scope) scope.textContent = ROLE_CONTRACT[state.role].scope;
}

function initRole() {
  let saved = null;
  try { saved = localStorage.getItem('ri_role'); } catch (e) {}
  state.role = VALID_ROLES.includes(saved) ? saved : 'consumer';
  renderRoleBar();
  applyRoleView(state.role);
}

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function pct(v) { return v == null ? '—' : (v * 100).toFixed(1) + '%'; }
function num(v) { return v == null ? '—' : Number(v).toLocaleString(); }
/* 95% 区间：直接读指标表的 Wilson 字段，不在前端现算（T11）。
   库里存的是「好评率」区间（与商品榜 wilson_lower 同向），这一列挨着差评率显示，
   所以取镜像：差评率区间 = [1 − upper, 1 − lower]（Wilson 对 p ↔ 1−p 严格对称）。
   缺值显示 —，不猜。 */
function ciText(lower, upper) {
  if (lower == null || upper == null) return '—';
  return pct(1 - upper) + '–' + pct(1 - lower);
}
/* 导出品类图为 PNG，供汇报留证；不依赖外部库 */
function exportChartPNG() {
  if (!catChart) return;
  const url = catChart.getDataURL({ type: 'png', pixelRatio: 2, backgroundColor: '#fff' });
  const a = document.createElement('a');
  a.href = url; a.download = '一级类目差评率排名.png';
  document.body.appendChild(a); a.click(); a.remove();
}

async function api(path, opts) {
  const r = await fetch(path, opts);
  const d = await r.json();
  if (!r.ok || d.ok === false) throw new Error(d.error || `HTTP ${r.status}`);
  return d;
}

/* 洞察页数据单独加载，不阻塞看板首屏 */
async function loadAuxData() {
  const [profile, insight] = await Promise.all([
    api('/api/profile'), api('/api/insight')
  ]);
  window.PROFILE_DATA = profile;
  window.INSIGHT_DATA = insight;
  window.dispatchEvent(new Event('aux-ready'));
}

const AXIS_COLOR = '#6f7985';
const LINE_COLOR = '#e2e5e9';
const GRID_COLOR = '#edf0f3';
const TOOLTIP = {
  backgroundColor: '#ffffff', borderColor: '#e2e5e9', borderWidth: 1,
  padding: [8, 10], textStyle: { color: '#151b22', fontSize: 12 },
  extraCssText: 'box-shadow:0 4px 14px rgba(16,24,40,.12);border-radius:4px;',
};
function valueAxis(extra) {
  return Object.assign({
    type: 'value',
    axisLabel: { fontSize: 11, color: AXIS_COLOR },
    axisLine: { show: true, lineStyle: { color: LINE_COLOR } },
    axisTick: { show: false },
    splitLine: { lineStyle: { color: GRID_COLOR } },
  }, extra || {});
}

/* ---------- 关键指标：数值全部来自接口返回 ---------- */
/* 指标口径文案：与报告页「指标口径」折叠区同源，纯说明文字，不含任何计算数字 */
const KPI_DEFS = {
  total: '清洗去重后进入指标表的评分事务条数。空评论按口径 A 保留，只标记不丢弃。来源 category_l1_metrics.total 求和。',
  cats: '指标表中样本充足（confident）的一级类目数量。',
  worst: '差评率 = 差评条数 ÷（好评 + 差评），不含中性；按一级类目取最大值。来源 category_l1_metrics。',
  evidence: '评论库中带来源编号、可按 source_id 调取原文的索引记录数。来源 review_index.db。',
};

/* 统一悬浮提示：短延迟、气泡挂在 body 上（不受卡片 overflow 裁剪），替代原生 title。
   只做文案展示，不参与任何数据计算。 */
let tipTimer = null;
function initTips() {
  const box = document.createElement('div');
  box.id = 'tipBox';
  box.setAttribute('role', 'tooltip');
  document.body.appendChild(box);
  const hide = () => { clearTimeout(tipTimer); box.classList.remove('show'); };
  const show = el => {
    const txt = el.getAttribute('data-tip') || '';
    if (!txt) return;
    box.textContent = txt;
    box.classList.add('show');
    const r = el.getBoundingClientRect();
    const w = box.offsetWidth, h = box.offsetHeight;
    let left = r.left + r.width / 2 - w / 2;
    left = Math.max(8, Math.min(left, window.innerWidth - w - 8));
    let top = r.bottom + 8;
    if (top + h > window.innerHeight - 8) top = r.top - h - 8;
    box.style.left = left + 'px';
    box.style.top = top + 'px';
  };
  const target = e => (e.target && e.target.closest) ? e.target.closest('[data-tip]') : null;
  document.addEventListener('mouseover', e => {
    const el = target(e);
    if (!el) return;
    clearTimeout(tipTimer);
    tipTimer = setTimeout(() => show(el), 120); // 短延迟，悬停即出
  });
  document.addEventListener('mouseout', e => { if (target(e)) hide(); });
  document.addEventListener('focusin', e => { const el = target(e); if (el) show(el); });
  document.addEventListener('focusout', hide);
  // 触屏没有 hover：点「?」显示、点别处收起；只在无 hover 的设备注册，桌面行为不变
  if (window.matchMedia && window.matchMedia('(hover: none)').matches) {
    document.addEventListener('click', e => {
      const el = target(e);
      if (el) { clearTimeout(tipTimer); show(el); } else hide();
    });
  }
  window.addEventListener('scroll', hide, true);
}
function renderKpi(cats) {
  const total = cats.reduce((s, c) => s + (c.total || 0), 0);
  const worst = cats.slice().filter(c => c.negative_rate != null)
    .sort((a, b) => b.negative_rate - a.negative_rate)[0];
  const best = cats.slice().filter(c => c.negative_rate != null)
    .sort((a, b) => a.negative_rate - b.negative_rate)[0];
  // 全站平均差评率：按可信类目的评分条数加权，纯前端聚合接口已返回的数据，不改口径
  const negSum = cats.reduce((s, c) => s + (c.negative || 0), 0);
  const posSum = cats.reduce((s, c) => s + (c.positive || 0), 0);
  const siteRate = (posSum + negSum) > 0 ? negSum / (posSum + negSum) : null;
  // 第二张卡的副标题给差评率区间（标题已经是类目数，不再重复类目）；
  // 三级类目总数 1,081 与「入榜 156 个」是两个口径，不适合塞进 12 字的副标题。
  const items = [
    { key: 'total', label: '纳入分析的评分', value: num(total),
      sub: '清洗后入表 · 逐条可追溯', cls: '', act: 'cat' },
    { key: 'cats', label: '一级类目', value: String(cats.length),
      sub: (worst && best) ? `差评率 ${pct(best.negative_rate)}–${pct(worst.negative_rate)}` : '—',
      cls: '', act: 'cat' },
    { key: 'worst', label: '差评率最高', value: pct(worst && worst.negative_rate),
      sub: worst ? `${worst.cat_l1} · 全站均值 ${pct(siteRate)}` : '—', cls: 'warn',
      act: 'worst', cat: worst && worst.cat_l1 },
    { key: 'evidence', label: '可回查证据', value: num(evidenceCount),
      sub: '按编号回查原文', cls: '', act: 'evidence' },
  ];
  $('kpiRow').innerHTML = items.map(i =>
    `<div class="kpi kpi-click" role="button" tabindex="0" data-act="${i.act}"` +
    `${i.cat ? ` data-cat="${esc(i.cat)}"` : ''}` +
    ` aria-label="${esc(i.label)}：${esc(i.value)}。点击查看">` +
    `<div class="kpi-label">${esc(i.label)}` +
    `<span class="kpi-info" data-tip="${esc(KPI_DEFS[i.key])}" aria-hidden="true">?</span></div>` +
    `<div class="kpi-value ${i.cls}">${i.value}</div>` +
    `<div class="kpi-sub" data-tip="${esc(i.sub)}">${esc(i.sub)}</div></div>`).join('');
  // 顶栏的类目数跟着接口走，不再写死在页面骨架里
  const navCats = $('navCats');
  if (navCats) navCats.textContent = '一级类目 ' + cats.length + ' 个';
}

/* 深色模式：切换 data-theme 属性，颜色全由 CSS 变量接管；偏好存本地 */
function toggleTheme() {
  const cur = document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
  const next = cur === 'dark' ? 'light' : 'dark';
  if (next === 'dark') document.documentElement.setAttribute('data-theme', 'dark');
  else document.documentElement.removeAttribute('data-theme');
  try { localStorage.setItem('ri-theme', next); } catch (e) { /* 隐私模式下忽略 */ }
}
(function initTheme() {
  let saved = null;
  try { saved = localStorage.getItem('ri-theme'); } catch (e) { /* ignore */ }
  if (saved === 'dark') document.documentElement.setAttribute('data-theme', 'dark');
})();

/* KPI 卡点击下钻：评分/类目→品类概览，差评率最高→选中该类目，证据→评论原文 */
function kpiDrill(act, cat) {
  if (act === 'cat') { goStage('cat'); return; }
  if (act === 'worst' && cat) { selectCat(cat); return; }
  if (act === 'evidence') {
    if (state.cat && state.aspect) goStage('evidence');
    else if (state.cat) selectCat(state.cat).then(() => goStage('aspect'));
    else { goStage('cat'); }
  }
}

/* ---------- ① 品类概览 ---------- */
async function loadCategories() {
  const d = await api('/api/categories');
  const cats = d.categories;
  window.ALL_CATS = cats;  // 缓存供 KPI 重算与均值参考线复用
  evidenceCount = d.evidence_count || 0;
  renderKpi(cats);

  const el = $('catChart');
  if (catChart) catChart.dispose();
  catChart = echarts.init(el);
  const items = cats.slice().reverse();
  const maxRate = Math.max.apply(null, items.map(c => c.negative_rate || 0));
  // 全站加权均值（用类目评分条数加权），作为参考线；纯前端聚合已返回数据
  const negAll = cats.reduce((s, c) => s + (c.negative || 0), 0);
  const posAll = cats.reduce((s, c) => s + (c.positive || 0), 0);
  const siteRate = (posAll + negAll) > 0 ? negAll / (posAll + negAll) : null;

  catChart.setOption({
    tooltip: Object.assign({}, TOOLTIP, {
      trigger: 'axis', axisPointer: { type: 'shadow' },
      formatter: p => {
        const c = items[p[0].dataIndex];
        return `<div style="font-weight:600;margin-bottom:3px">${esc(c.cat_l1)}</div>` +
          `差评率 <b>${pct(c.negative_rate)}</b><br/>` +
          `差评 ${num(c.negative)} 条 · 评分 ${num(c.total)} 条<br/>` +
          `最差方面 ${esc(c.worst_aspect ? c.worst_aspect.aspect + ' ' + pct(c.worst_aspect.negative_rate) : '—')}`;
      }
    }),
    grid: { left: 152, right: 64, top: 8, bottom: 30 },
    xAxis: valueAxis({
      max: v => Math.ceil(v.max * 100 + 2) / 100,
      axisLabel: { formatter: v => (v * 100).toFixed(0) + '%', fontSize: 11, color: AXIS_COLOR }
    }),
    yAxis: {
      type: 'category', data: items.map(c => c.cat_l1),
      axisLabel: { fontSize: 11, color: '#4a545f', margin: 12 },
      axisLine: { lineStyle: { color: LINE_COLOR } },
      axisTick: { show: false }
    },
    series: [{
      type: 'bar', barWidth: '58%',
      data: items.map(c => ({
        value: c.negative_rate,
        itemStyle: {
          color: c.negative_rate === maxRate ? '#a83a30' : '#26506f',
          borderRadius: [0, 2, 2, 0]
        }
      })),
      label: {
        show: true, position: 'right', distance: 6, fontSize: 10.5, color: AXIS_COLOR,
        formatter: p => pct(p.value)
      },
      emphasis: { itemStyle: { opacity: .86 } },
      // 全站均值参考线：让用户一眼看出哪些类目高于平均
      markLine: siteRate == null ? undefined : {
        silent: true, symbol: 'none',
        lineStyle: { color: '#8a6417', type: 'dashed', width: 1.4 },
        label: {
          formatter: '全站均值 ' + pct(siteRate), position: 'end',
          fontSize: 10, color: '#8a6417', backgroundColor: '#fff', padding: [2, 4],
          rotate: 0
        },
        data: [{ xAxis: siteRate }]
      }
    }]
  });
  catChart.on('click', p => selectCat(items[p.dataIndex].cat_l1));

  $('catTable').innerHTML =
    '<thead><tr><th>一级类目</th><th class="num">差评率</th><th class="num">95% 区间</th>' +
    '<th class="num">差评数</th><th class="num">评分总数</th><th>最差方面</th><th class="num">有文字评论</th></tr></thead><tbody>' +
    cats.map(c => {
      const rate = c.negative_rate || 0;
      return `<tr data-cat="${esc(c.cat_l1)}" class="${state.cat === c.cat_l1 ? 'sel' : ''}">` +
        `<td><strong>${esc(c.cat_l1)}</strong></td>` +
        `<td class="num${rate === maxRate ? ' hot-text' : ''}">${pct(c.negative_rate)}</td>` +
        `<td class="num ci">${ciText(c.wilson_lower, c.wilson_upper)}</td>` +
        `<td class="num">${num(c.negative)}</td>` +
        `<td class="num">${num(c.total)}</td>` +
        `<td>${c.worst_aspect ? esc(c.worst_aspect.aspect) + ' <span style="color:#6f7985">' + pct(c.worst_aspect.negative_rate) + '</span>' : '—'}</td>` +
        `<td class="num">${num(c.with_comment)}</td></tr>`;
    }).join('') + '</tbody>';
  enhanceTable($('catTable'), { pageSize: 15, name: '一级类目差评率' });
}

/* ---------- ② 方面结构 ---------- */
async function getAspects(cat) {
  return (await api('/api/aspects?cat_l1=' + encodeURIComponent(cat))).aspects;
}
async function selectCat(cat) {
  state.cat = cat;
  state.aspect = null;
  updateContext();
  const rows = await getAspects(cat);
  $('aspectCat').textContent = cat;
  const list = rows.filter(a => a.positive_rate != null)
    .sort((a, b) => (b.negative_rate || 0) - (a.negative_rate || 0));
  const maxRate = Math.max.apply(null, list.map(a => a.negative_rate || 0));
  const negSum = list.reduce((s, a) => s + (a.negative || 0), 0);
  const posSum = list.reduce((s, a) => s + (a.positive || 0), 0);
  const siteRate = (posSum + negSum) > 0 ? negSum / (posSum + negSum) : null;
  $('aspectTable').innerHTML =
    '<thead><tr><th>评价方面</th><th class="num">差评率</th><th>占比</th>' +
    '<th class="num">95% 区间</th><th class="num">提及次数</th>' +
    '<th class="num">好评率</th><th>样本置信度</th><th></th></tr></thead><tbody>' +
    (list.map(a => {
      const rate = a.negative_rate || 0;
      // 占比条：差评/好评/中性三段，宽度按提及次数占比，纯 CSS 无图
      const pBad = a.mentions ? (a.negative || 0) / a.mentions * 100 : 0;
      const pGood = a.mentions ? (a.positive || 0) / a.mentions * 100 : 0;
      return `<tr data-cat="${esc(cat)}" data-aspect="${esc(a.aspect)}">` +
        `<td><strong>${esc(a.aspect)}</strong></td>` +
        `<td class="num${rate === maxRate ? ' hot-text' : ''}">${pct(a.negative_rate)}</td>` +
        `<td><div class="mix-bar" title="差评 ${pct(pBad / 100)} · 好评 ${pct(pGood / 100)} · 其余中性/未命中">` +
        `<i class="mix-bad" style="width:${pBad.toFixed(1)}%"></i>` +
        `<i class="mix-good" style="width:${pGood.toFixed(1)}%"></i></div></td>` +
        `<td class="num ci">${ciText(a.wilson_lower, a.wilson_upper)}</td>` +
        `<td class="num">${num(a.mentions)}</td>` +
        `<td class="num">${pct(a.positive_rate)}</td>` +
        `<td>${a.confident ? '<span class="badge ok">充足</span>' : '<span class="badge plain">不足</span>'}</td>` +
        `<td class="action"><button type="button" class="link-btn">查看原文</button></td></tr>`;
    }).join('') || '<tr><td colspan="8"><div class="empty">该品类暂无可用的方面数据</div></td></tr>') +
    '</tbody>';
  enhanceTable($('aspectTable'), { pageSize: 20, name: cat + '-评价方面' });
  goStage('aspect');
  renderQuick();
}

/* ---------- ③ 评论原文 ---------- */
async function getNegatives(cat, aspect) {
  return await api('/api/negatives?cat_l1=' + encodeURIComponent(cat) +
    '&aspect=' + encodeURIComponent(aspect) + '&limit=10');
}
async function selectAspect(cat, aspect) {
  state.aspect = aspect;
  updateContext();
  $('evidenceTitle').textContent = cat + ' / ' + aspect + ' 差评原文';
  const box = $('evidenceList');
  box.innerHTML = '<div class="empty">正在从评论库检索…</div>';
  const d = await getNegatives(cat, aspect);
  const rows = d.reviews || [];
  box.innerHTML = rows.length ? rows.map(r =>
    `<article class="evidence">` +
    `<div class="evidence-head">` +
    `<span class="sid" onclick="showEvidence('${esc(r.source_id)}')">${esc(r.source_id)}</span>` +
    `<span>${esc(r.rating)} 星</span>` +
    `<span>${esc(r.cat_l3 || '未标注类目')}</span>` +
    `<span>${esc(r.year || '—')}</span>` +
    `</div>` +
    `<p class="evidence-text">${esc((r.text || '').slice(0, 180))}</p>` +
    `</article>`).join('') :
    '<div class="empty"><div>该组合未检索到差评原文；指标表数字仍可查询</div>' +
    '<button class="text-btn empty-guide" onclick="goStage(\'aspect\')">返回方面结构换一个方面</button></div>';
  goStage('evidence');
  renderQuick();
  // 窗口较矮时原文区可能在视口下方，自动滚过去，避免"点了没反应"的错觉
  const stageEl = $('stage-evidence');
  if (stageEl && stageEl.scrollIntoView) {
    stageEl.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
}

/* 证据抽屉附带的指标值：从已加载的指标表缓存里按品类/方面查，不另发请求、不现算口径。
   ALL_CATS 来自 /api/categories，INSIGHT_DATA.cat_aspect 来自 /api/insight。 */
function drawerMetricHtml(cat, aspect) {
  const cats = window.ALL_CATS || [];
  const ins = window.INSIGHT_DATA || {};
  let html = '';
  const c = cat ? cats.find(x => x.cat_l1 === cat) : null;
  if (c) {
    html += '<div><div class="k">该品类差评率</div><div class="v">' + pct(c.negative_rate) +
      ' · 评分 ' + num(c.total) + ' 条</div></div>' +
      '<div><div class="k">该品类最差方面</div><div class="v">' +
      (c.worst_aspect ? esc(c.worst_aspect.aspect) + ' ' + pct(c.worst_aspect.negative_rate) : '—') +
      '</div></div>';
  }
  if (cat && aspect) {
    const cell = (ins.cat_aspect || []).find(x => x.cat === cat && x.aspect === aspect);
    if (cell && cell.bad_rate != null) {
      html += '<div><div class="k">该品类·该方面</div><div class="v">' + esc(aspect) + ' ' +
        pct(cell.bad_rate) + ' · 提及 ' + num(cell.mentions) + ' 次</div></div>';
    }
  }
  return html;
}

async function showEvidence(sid) {
  $('drawerMeta').textContent = sid;
  $('drawerInfo').innerHTML = '';
  $('drawerBody').textContent = '正在调取…';
  openDrawer();
  try {
    const d = await api('/api/evidence?source_id=' + encodeURIComponent(sid));
    const e = d.evidence;
    if (!e) {
      $('drawerBody').textContent = '评论库中没有找到该来源编号对应的记录。';
    } else {
      $('drawerInfo').innerHTML =
        `<div><div class="k">评分星级</div><div class="v">${esc(e.rating || '—')} 星</div></div>` +
        `<div><div class="k">所属类目</div><div class="v">${esc((e.cat_l1 || '') + (e.cat_l3 ? ' / ' + e.cat_l3 : ''))}</div></div>` +
        `<div><div class="k">商品名称</div><div class="v">${esc(e.product_name || '—')}</div></div>` +
        `<div><div class="k">评论年份</div><div class="v">${esc(e.year || '—')}</div></div>` +
        drawerMetricHtml(e.cat_l1, state.aspect);
      $('drawerBody').textContent = e.text || '（该记录无评论正文）';
    }
  } catch (err) {
    $('drawerBody').textContent = '原文调取失败：' + err.message;
  }
}
let drawerLastFocus = null;
function openDrawer() {
  const ov = $('overlay');
  if (!ov) return;
  if (!drawerLastFocus) drawerLastFocus = document.activeElement;
  ov.style.display = '';
  const close = ov.querySelector('.drawer-close');
  if (close) close.focus({ preventScroll: true });
}
function closeDrawer() {
  const ov = $('overlay');
  if (!ov) return;
  ov.style.display = 'none';
  if (drawerLastFocus && drawerLastFocus.focus) drawerLastFocus.focus({ preventScroll: true });
  drawerLastFocus = null;
}
/* 抽屉打开时 Tab 在抽屉内循环，Esc 由全局键盘监听关闭 */
function trapDrawerTab(e) {
  const ov = $('overlay');
  if (!ov || ov.style.display === 'none') return;
  if (e.key === 'Escape') { e.preventDefault(); closeDrawer(); return; }
  if (e.key !== 'Tab') return;
  const items = Array.from(ov.querySelectorAll('button, [href], [tabindex]:not([tabindex="-1"])'))
    .filter(el => !el.disabled && el.offsetParent !== null);
  if (!items.length) return;
  const first = items[0], last = items[items.length - 1];
  if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
  else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
}

/* ---------- ④ 商品排名 ---------- */
async function getProducts(cat) {
  return (await api('/api/top-products?cat_l1=' + encodeURIComponent(cat) + '&limit=15')).products;
}
async function selectProductStage(cat) {
  if (cat) state.cat = cat;
  updateContext();
  $('productCat').textContent = (state.cat || '全部类目') + ' · 商品口碑排名';
  const table = $('productTable');
  table.innerHTML = '<tbody><tr><td><div class="empty">正在读取商品指标…</div></td></tr></tbody>';
  const rows = await getProducts(state.cat || '');
  const body = rows.length ? rows.map((p, i) => {
    const score = p.rank_score == null ? '—' : Number(p.rank_score).toFixed(3);
    const flag = p.sample_ok ? (p.display_flag === '样本不足' ? '样本不足' : '已入榜') : '样本不足';
    return `<tr>` +
      `<td class="num">${i + 1}</td>` +
      `<td title="${esc(p.product_name)}">${esc(p.product_name)}</td>` +
      `<td class="num">${score}</td>` +
      `<td class="num">${num(p.total)}</td>` +
      `<td class="num">${num(p.with_comment)}</td>` +
      `<td class="num">${num(p.negative)}</td>` +
      `<td><span class="badge ${flag === '已入榜' ? 'ok' : 'plain'}">${flag}</span></td></tr>`;
  }).join('') : '<tr><td colspan="7"><div class="empty">该品类暂无商品排名数据</div></td></tr>';
  $('productTable').innerHTML =
    '<thead><tr><th class="num">排名</th><th>商品名称</th><th class="num">可信下界</th>' +
    '<th class="num">评分条数</th><th class="num">有文字评论</th><th class="num">差评数</th>' +
    '<th>状态</th></tr></thead><tbody>' + body + '</tbody>';
  enhanceTable($('productTable'), { pageSize: 15, name: (state.cat || '全部') + '-商品口碑榜' });
}

/* ---------- 表格通用增强：排序 / 搜索 / 分页 / 复制 / 计数 / 导出CSV ----------
   输入是已渲染好的 <table>（thead + tbody），函数把它升级成可交互表；
   只在前端对已返回的行做排序和分页，不改任何指标口径、不额外的后端请求。 */
const _tables = new WeakMap(); // table -> {rows:[{html,cells,sortVals}], page, size, q, sortIdx, sortDir}
function enhanceTable(table, opt) {
  if (!table || !table.tHead) return;
  // 无障碍：屏幕阅读器需要表格标题与列范围；标题视觉隐藏，不影响版式
  if (!table.caption) {
    const cap = document.createElement('caption');
    cap.className = 'sr-only';
    cap.textContent = (opt && opt.name) || table.dataset.csvName || '数据表';
    table.insertBefore(cap, table.firstChild);
  }
  Array.from(table.tHead.rows[0].cells).forEach(th => { th.scope = 'col'; });
  const size = (opt && opt.pageSize) || 10;
  const headerRow = table.tHead.rows[0];
  const heads = Array.from(headerRow.cells);
  // 给表头加序号与排序标记（末列操作列不排序）
  heads.forEach((th, i) => {
    th.dataset.col = i;
    if (!th.dataset.noSort && th.textContent.trim()) {
      th.classList.add('sortable');
      th.title = '点击排序';
    }
  });
  const state = { rows: [], page: 1, size, q: '', sortIdx: -1, sortDir: 1 };
  Array.from(table.tBodies[0].rows).forEach(tr => {
    const cells = Array.from(tr.cells).map(td => (td.textContent || '').trim());
    state.rows.push({ html: tr.outerHTML, cells, cls: tr.className });
  });
  _tables.set(table, state);

  // 包一层：工具栏 + 表格 + 分页条（重复渲染时复用已有工具条，避免叠加）
  const box = table.parentElement;
  if (!box) return;
  let bar = box.querySelector(':scope > .tbl-bar');
  let pager = box.querySelector(':scope > .tbl-pager');
  if (!bar) {
    bar = document.createElement('div');
    bar.className = 'tbl-bar';
    bar.innerHTML =
      '<div class="tbl-bar-l"><span class="tbl-count"></span></div>' +
      '<div class="tbl-bar-r">' +
      '<input class="tbl-search" type="search" placeholder="筛选表格…" aria-label="筛选表格">' +
      '<button class="text-btn tbl-csv" type="button">导出 CSV</button>' +
      '</div>';
    box.insertBefore(bar, table);
  }
  if (!pager) {
    pager = document.createElement('div');
    pager.className = 'tbl-pager';
    box.appendChild(pager);
  }
  // 重新渲染时清空搜索与排序状态
  state.q = ''; bar.querySelector('.tbl-search').value = '';

  const countEl = bar.querySelector('.tbl-count');
  const search = bar.querySelector('.tbl-search');
  const csvBtn = bar.querySelector('.tbl-csv');

  function sortVal(row, idx) {
    const raw = row.cells[idx] || '';
    const m = raw.replace(/[,%\s]/g, '');
    const n = Number(m);
    return isFinite(n) && m !== '' ? n : null;
  }
  function apply() {
    let rows = state.rows.slice();
    if (state.q) {
      const q = state.q.toLowerCase();
      rows = rows.filter(r => r.cells.some(c => c.toLowerCase().includes(q)));
    }
    if (state.sortIdx >= 0) {
      const i = state.sortIdx, dir = state.sortDir;
      rows.sort((a, b) => {
        const av = sortVal(a, i), bv = sortVal(b, i);
        if (av != null && bv != null) return (av - bv) * dir;
        return (a.cells[i] || '').localeCompare(b.cells[i] || '', 'zh') * dir;
      });
    }
    const total = rows.length;
    const pages = Math.max(1, Math.ceil(total / state.size));
    if (state.page > pages) state.page = pages;
    const start = (state.page - 1) * state.size;
    const shown = rows.slice(start, start + state.size);
    table.tBodies[0].innerHTML = shown.length
      ? shown.map(r => r.html).join('')
      : `<tr><td colspan="${heads.length}"><div class="empty">没有匹配的行，试试调整筛选词</div></td></tr>`;
    countEl.textContent = total
      ? `共 ${total} 条 · 当前显示 ${start + 1}–${start + shown.length} 条` : '共 0 条';
    pager.innerHTML = total > state.size
      ? `<button class="pg-btn" data-pg="prev" ${state.page <= 1 ? 'disabled' : ''}>上一页</button>` +
        `<span class="pg-info">${state.page} / ${pages}</span>` +
        `<button class="pg-btn" data-pg="next" ${state.page >= pages ? 'disabled' : ''}>下一页</button>`
      : '';
    heads.forEach((th, i) => {
      th.classList.toggle('sorted', i === state.sortIdx);
      th.dataset.dir = i === state.sortIdx ? (state.sortDir > 0 ? 'asc' : 'desc') : '';
    });
  }
  // 事件只绑定一次；处理器实时从 WeakMap 取最新 state（表格会反复重渲染）
  if (table.dataset.enhanced !== '1') {
    table.dataset.enhanced = '1';
    table.addEventListener('click', e => {
      const th = e.target.closest('th.sortable');
      if (!th) return;
      const s = _tables.get(table);
      const i = Number(th.dataset.col);
      if (s.sortIdx === i) s.sortDir *= -1;
      else { s.sortIdx = i; s.sortDir = 1; }
      s.page = 1; s.apply();
    });
    search.addEventListener('input', () => {
      const s = _tables.get(table); s.q = search.value.trim(); s.page = 1; s.apply();
    });
    pager.addEventListener('click', e => {
      const b = e.target.closest('.pg-btn'); if (!b) return;
      const s = _tables.get(table);
      s.page += b.dataset.pg === 'next' ? 1 : -1; s.apply();
    });
    csvBtn.addEventListener('click', () => {
      const s = _tables.get(table);
      const hs = Array.from(table.tHead.rows[0].cells).map(h => h.textContent.trim());
      const lines = [hs.join(',')]
        .concat(s.rows.map(r => r.cells.map(c => '"' + c.replace(/"/g, '""') + '"').join(',')));
      const blob = new Blob(['\ufeff' + lines.join('\n')], { type: 'text/csv;charset=utf-8' });
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = (table.dataset.csvName || '表格') + '.csv';
      document.body.appendChild(a); a.click(); a.remove();
      URL.revokeObjectURL(a.href);
    });
  }
  state.apply = apply;   // 暴露给事件处理器
  table.dataset.csvName = (opt && opt.name) || '表格';
  apply();
}

/* ---------- 阶段切换 ---------- */
function goStage(name) {
  state.stage = name;
  ['cat', 'aspect', 'evidence', 'product'].forEach(s => {
    $('stage-' + s).style.display = s === name ? '' : 'none';
  });
  document.querySelectorAll('.step-btn').forEach(b =>
    b.classList.toggle('active', b.dataset.stage === name));
  if (name === 'aspect' && !state.cat) {
    $('aspectTable').innerHTML =
      '<tbody><tr><td><div class="empty">请先在品类概览中选择一个一级类目</div></td></tr></tbody>';
  }
  if (name === 'evidence' && !state.aspect) {
    $('evidenceList').innerHTML =
      '<div class="empty">请先在方面结构中选择一个评价方面</div>';
  }
  if (name === 'product') selectProductStage(state.cat);
}

/* ---------- 上下文联动 ---------- */
function updateContext() {
  const parts = [];
  if (state.cat) parts.push(state.cat);
  if (state.aspect) parts.push(state.aspect);
  $('contextText').style.display = parts.length ? 'none' : '';
  $('contextClear').style.display = parts.length ? '' : 'none';
  let host = $('contextChipBox');
  if (!host) {
    host = document.createElement('span');
    host.id = 'contextChipBox';
    $('contextBar').insertBefore(host, $('contextClear'));
  }
  host.innerHTML = parts.map(p => `<span class="context-chip">${esc(p)}</span>`).join('');
  // 切换筛选后，右侧已有回答仍对应提问当时的上下文，明确提示而不是让它看起来跟着变了
  const stale = $('contextStale');
  if (stale) {
    const chat = $('chat');
    const hasAnswer = !!(chat && chat.querySelector('.msg.agent'));
    const changed = hasAnswer &&
      ((state.askedCat !== undefined && state.cat !== state.askedCat) ||
       (state.askedAspect !== undefined && state.aspect !== state.askedAspect));
    stale.style.display = changed ? '' : 'none';
    if (changed) stale.textContent = '筛选已切换，右侧历史回答仍对应提问时的上下文';
  }
}
function clearContext() {
  state.cat = null; state.aspect = null;
  updateContext(); renderQuick();
}

/* ---------- 对话区 ---------- */
function resetChat() {
  $('chat').innerHTML =
    '<div class="notice"><h3>查询说明</h3>' +
    '<p>按预设规则调用指标表查询、评论检索与原文调取三项只读工具。回答中的数字取自指标表，结论附来源编号；无证据支撑的问题不作答。</p>' +
    '<p class="notice-examples">可问：各品类差评率排名 · 某品类的差评集中在哪些方面 · 某方面的差评原文</p></div>';
}

function pushUser(q) {
  const d = document.createElement('div');
  d.className = 'msg user'; d.textContent = q;
  $('chat').appendChild(d); scrollChatToBottom();
}

const TABLE_LABEL = {
  category_l1_metrics: '一级类目指标表', aspect_l1_metrics: '一级类目 · 方面指标表',
  product_rank_metrics: '商品可信榜', category_l3_metrics: '三级类目指标表',
  year_metrics: '年度指标表', aspect_product_metrics: '商品 · 方面指标表'
};
function toolName(c) {
  const p = c.params || {};
  if (c.tool === 'query_metrics') {
    return {
      title: '指标表查询 · ' + (TABLE_LABEL[p.table] || p.table || ''),
      sub: '参数 ' + Object.keys(p).map(k => k + '=' + p[k]).join(' · ')
    };
  }
  if (c.tool === 'search_reviews') {
    return {
      title: '评论检索',
      sub: '关键词「' + (p.query || '') + '」' + (p.label === 0 ? ' · 仅差评' : '') +
        (p.cat_l1 ? ' · ' + p.cat_l1 : '') + ' · 返回 ' + (p.top_k || '') + ' 条'
    };
  }
  if (c.tool === 'get_evidence') {
    return { title: '原文调取', sub: '来源编号 ' + (p.review_ids || []).length + ' 条' };
  }
  return { title: c.tool, sub: JSON.stringify(p) };
}

function fmtText(s) {
  return esc(s)
    .replace(/好评率\s*([01]\.\d+)/g, (m, v) => '好评率 ' + (Number(v) * 100).toFixed(2) + '%')
    .replace(/(\d{5,})/g, m => Number(m).toLocaleString());
}

const TABLE_NAME = {
  category_l1_metrics: '一级类目指标表', aspect_l1_metrics: '一级类目 · 方面指标表',
  product_rank_metrics: '商品可信榜', category_l3_metrics: '三级类目指标表',
  year_metrics: '年度指标表', aspect_product_metrics: '商品 · 方面指标表'
};

function rateText(v, digits = 1) {
  if (v == null || v === '') return '—';
  const n = Number(v);
  if (!isFinite(n)) return '—';
  return n <= 1 ? (n * 100).toFixed(digits) + '%' : n.toFixed(digits) + '%';
}

/* 指标表按表结构渲染列，避免把整段中文再贴一遍 */
function metricTable(block, role) {
  const rows = (block.rows || []).slice(0, 6);
  const table = block.table;
  // 商家视角多给一列 95% 区间：同一份数据，不新增数字，只是把库里已有的 Wilson 字段露出来
  const showCi = role === 'merchant';
  let head, body;
  if (table === 'aspect_l1_metrics') {
    head = '<th>评价方面</th><th class="num">差评率</th>' +
      (showCi ? '<th class="num">95% 区间</th>' : '') +
      '<th class="num">提及次数</th><th class="num">好评率</th>';
    body = rows.map((r, i) => `<tr><td>${esc(r.aspect)}</td><td class="num${i === 0 ? ' hot' : ''}">${rateText(r.negative_rate)}</td>` +
      (showCi ? `<td class="num ci">${ciText(r.wilson_lower, r.wilson_upper)}</td>` : '') +
      `<td class="num">${num(r.mentions)}</td><td class="num">${rateText(r.positive_rate)}</td></tr>`).join('');
  } else if (table === 'category_l1_metrics') {
    head = '<th>一级类目</th><th class="num">差评率</th>' +
      (showCi ? '<th class="num">95% 区间</th>' : '') +
      '<th class="num">评分条数</th><th class="num">差评数</th>';
    body = rows.map((r, i) => {
      const neg = r.positive_rate == null ? null : 1 - Number(r.positive_rate);
      return `<tr><td>${esc(r.cat_l1 || '—')}</td><td class="num${i === 0 ? ' hot' : ''}">${rateText(neg)}</td>` +
        (showCi ? `<td class="num ci">${ciText(r.wilson_lower, r.wilson_upper)}</td>` : '') +
        `<td class="num">${num(r.total)}</td><td class="num">${num(r.negative)}</td></tr>`;
    }).join('');
  } else if (table === 'product_rank_metrics') {
    head = '<th>商品</th><th class="num">可信下界</th><th class="num">评分条数</th><th class="num">差评数</th>';
    body = rows.map(r => `<tr><td title="${esc(r.product_name)}">${esc(r.product_name)}</td>` +
      `<td class="num">${r.wilson_lower == null ? '—' : Number(r.wilson_lower).toFixed(3)}</td>` +
      `<td class="num">${num(r.total)}</td><td class="num">${num(r.negative)}</td></tr>`).join('');
  } else {
    const key = table === 'category_l3_metrics' ? 'cat_l3' : table === 'year_metrics' ? 'year' : 'cat_l1';
    head = '<th>对象</th><th class="num">样本量</th><th class="num">好评率</th>';
    body = rows.map(r => `<tr><td>${esc(r[key] || '—')}</td><td class="num">${num(r.total || r.mentions)}</td>` +
      `<td class="num">${rateText(r.positive_rate)}</td></tr>`).join('');
  }
  const note = table === 'category_l1_metrics'
    ? '<div class="ans-note">差评率按好评率互补口径换算，口径与指标表一致。</div>' : '';
  head = head.replace(/<th/g, '<th scope="col"');
  return `<table class="ans-table"><caption class="sr-only">${esc(TABLE_NAME[table] || table)}</caption>` +
    `<thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>` + note;
}

/* 回答拆成「指标数据 / 评论证据」两段：指标来自接口结构化字段，原话逐条挂编号。
   身份只调顺序与读法：消费者先原话后指标，商家/厂家先指标后原话；数字与编号不变。 */
function renderAnswer(d) {
  const text = d.answer || '';
  const metrics = d.metrics || [];
  if (text.startsWith('拒答')) {
    return '<div class="ans-reject">' + esc(text.replace(/^拒答：/, '')) + '</div>';
  }
  const roleKey = ROLE_CONTRACT[d.role] ? d.role : state.role;
  const cfg = ROLE_CONTRACT[roleKey];
  const cut = text.indexOf('评论原话：');
  const metricText = (cut >= 0 ? text.slice(0, cut) : text).trim();
  const quoteText = cut >= 0 ? text.slice(cut + '评论原话：'.length).trim() : '';

  let degradeHtml = '';
  // 降级回答必须显式标出来，不能看起来和「有原文证据」的回答一样
  if (d.degraded) {
    degradeHtml = '<div class="ans-degrade"><b>降级输出：仅有指标，没有可回查的原文编号。</b>' +
      '下面的数字来自指标表，但本轮没有检索到可挂 source_id 的评论原文，' +
      '请按「指标口径」引用，不要当作带证据的结论。</div>';
  }

  let metricHtml = '';
  if (metrics.length) {
    metrics.forEach(b => {
      metricHtml += '<section class="ans-section"><div class="ans-title">' +
        `<span><b>指标数据 · ${esc(TABLE_NAME[b.table] || b.table)}</b></span>` +
        `<span>共 ${(b.rows || []).length} 项</span></div>` + metricTable(b, roleKey) + '</section>';
    });
  }
  let textHtml = '';
  if (!metrics.length) {
    const roleHeaders = ['根据指标表与评论证据：',
      '以下是与问题相关的评论数据与原文证据（供避坑参考）：',
      '以下是相关指标数据与原文证据（供问题定位与优先级判断）：',
      '以下是相关指标数据与原文证据（供缺陷线索梳理）：'];
    const lines = metricText.split('\n').map(s => s.trim()).filter(Boolean)
      .filter(s => !roleHeaders.includes(s))
      .map(s => s.replace(/^-\s*/, ''))
      .filter(s => !s.startsWith('（以上数字') && !s.startsWith('（仅基于') &&
                   !s.startsWith('（本回答仅含指标') &&
                   !s.startsWith('（本数据') && !s.startsWith('（以下为'));
    if (lines.length) {
      textHtml = '<section class="ans-section"><div class="ans-title"><span><b>回答</b></span>' +
        '<span>未关联指标表</span></div><div class="ans-text">' +
        lines.map(s => '<p>' + fmtText(s) + '</p>').join('') + '</div></section>';
    }
  }

  let evidenceHtml = '';
  if (cut >= 0) {
    const ids = [];
    quoteText.split('\n').map(s => s.trim()).filter(Boolean).forEach(line => {
      const m = line.match(/^[-•]?\s*\[(yf_amazon:\d+:\d+)\]/);
      if (m) ids.push(m[1]);
    });
    evidenceHtml = '<section class="ans-section"><div class="ans-title">' +
      '<span><b>评论证据</b></span><span>' +
      (ids.length ? '共 ' + ids.length + ' 条 · 可回查' : '未检索到原文') +
      '</span></div>';
    evidenceHtml += ids.length
      ? '<div class="chips">' + ids.slice(0, 6).map(id =>
          `<span class="chip" role="button" tabindex="0" onclick="showEvidence('${esc(id)}')"` +
          ` onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();this.click();}">${esc(id)}</span>`).join('') +
        (ids.length > 6 ? `<span class="chips-more">另 ${ids.length - 6} 条</span>` : '') + '</div>'
      : '<div class="ans-text"><p>未检索到评论原文。</p></div>';
    evidenceHtml += '</section>';
  }

  const readHtml = cfg.read ? '<div class="ans-read">' + esc(cfg.read) + '</div>' : '';
  // T23：模型写的解读段（数字与编号已过后端校验，不合格时后端回落模板、这里为空）
  const narrative = (d.narrative || '').trim();
  let narrativeHtml = '';
  if (narrative) {
    const fromCache = d.answerer_cache === 'hit';
    narrativeHtml = '<section class="ans-section"><div class="ans-title">' +
      '<span><b>解读</b></span><span>模型基于指标与原文组织' +
      (fromCache ? ' · 本机缓存' : '') + '</span></div>' +
      '<div class="ans-text">' +
      narrative.split(/\n+/).map(s => s.trim()).filter(Boolean)
        .map(s => '<p>' + fmtText(s) + '</p>').join('') + '</div></section>';
  }
  // 用了模型却回落模板时把原因说出来，别让「模板腔」看起来像是模型写的
  const answererNote = (d.answerer && d.answerer_fallback_reason && !narrative)
    ? '<div class="ans-note">解读段由模板生成：' + esc(d.answerer_fallback_reason) + '</div>' : '';
  const main = cfg.answerOrder === 'evidence_first'
    ? evidenceHtml + metricHtml + textHtml
    : metricHtml + textHtml + evidenceHtml;
  const h = degradeHtml + readHtml + answererNote + narrativeHtml + main;
  if (!h) return '<section class="ans-section"><div class="ans-text"><p>' + fmtText(text) + '</p></div></section>';
  return h;
}

function roleNextStep(role, d) {
  const tables = (d.metrics || []).map(b => b.table);
  if (role === 'consumer') {
    if (state.cat) {
      return { stage: 'product',
               label: tables.includes('product_rank_metrics')
                 ? '去 04 商品排名，点开榜上商品的差评原文 →'
                 : '去 04 商品排名，先看该品类哪款口碑稳 →' };
    }
    return { stage: 'cat', label: '先选一个品类，再看该品类的商品排名 →' };
  }
  if (role === 'merchant') {
    if (state.cat) {
      return { stage: 'aspect',
               label: tables.includes('aspect_l1_metrics')
                 ? '看该品类的方面结构与分母，定位该改哪个环节 →'
                 : '看该品类的方面结构，定位该改哪个环节 →' };
    }
    return { stage: 'cat', label: '先看一级类目差评率排名，找问题集中的类目 →' };
  }
  if (state.cat && state.aspect) {
    return { stage: 'evidence', label: '逐条看该方面的差评原话，核对具体问题 →' };
  }
  if (state.cat) {
    return { stage: 'aspect', label: '先选一个方面，再看该方面的差评原话 →' };
  }
  return { stage: 'cat', label: '先选品类与方面，再看原话 →' };
}

function pushAgent(d) {
  const box = document.createElement('div');
  box.className = 'msg agent';
  const hasNum = (d.tool_calls || []).some(c => c.tool === 'query_metrics' && c.ok);
  if (!hasNum) box.classList.add('plain');

  const roleKey = ROLE_CONTRACT[d.role] ? d.role : state.role;
  const roleLabel = ROLE_CONTRACT[roleKey].label;
  let h = '<div class="msg-head"><span>指标问答 · ' + esc(roleLabel) + '视角</span><span>' +
    (d.elapsed != null ? d.elapsed + ' 秒' : '') + '</span></div><div class="msg-body">';
  h += renderAnswer(d);

  // 回答后的下一步：只跳现有阶段、沿用当前筛选，不新增取数；放在执行轨迹之前，先给行动再看细节
  const next = d.rejected ? null : roleNextStep(roleKey, d);
  if (next) {
    h += '<button class="ans-next" type="button" onclick="goStage(\'' + next.stage + '\')">' +
      esc(next.label) + '</button>';
  }

  const calls = d.tool_calls || [];
  if (calls.length) {
    h += '<details class="trace"><summary class="trace-head"><span>执行轨迹</span><span>' +
      calls.length + ' 步 · 只读工具</span></summary>';
    h += calls.map((c, i) => {
      const t = toolName(c);
      return '<div class="trace-step ' + (c.ok ? '' : 'fail') + '">' +
        '<div class="trace-no">' + String(i + 1).padStart(2, '0') + '</div>' +
        '<div class="trace-main">' + esc(t.title) +
        '<span class="trace-params">' + esc(t.sub) + '</span></div>' +
        '<div class="trace-status">' + (c.ok ? '完成' : '失败') + '</div></div>';
    }).join('') + '</details>';
  }

  if ((d.metrics || []).length) {
    const ok = d.consistency && d.consistency.check_pass;
    h += '<div class="guard ' + (ok ? '' : 'fail') + '"><i></i>数字一致性校验：' +
      (ok ? '通过，回答中的数字均可回溯至指标表' : '未通过，请核对数据来源') + '</div>';
  }
  // 身份免责：按后端回传的 role 取对应脚注，与后端 ROLE_CONFIG 文案一致
  if (!d.rejected && ROLE_CONTRACT[roleKey] && ROLE_CONTRACT[roleKey].foot) {
    h += '<div class="role-foot">' + esc(ROLE_CONTRACT[roleKey].foot) + '</div>';
  }
  h += '</div>';
  box.innerHTML = h;
  $('chat').appendChild(box);
  scrollChatToBottom();
}

function scrollChatToBottom() {
  const chat = $('chat');
  const toBottom = () => { chat.scrollTop = chat.scrollHeight; };
  toBottom();
  setTimeout(toBottom, 120);
}

/* ---------- 模型设置（T24：页面配置 + 本机缓存） ----------
   两处「记忆」分工：
   1) 服务端 outputs/large/query/model_config.json 是唯一事实来源（含 Key，只回掩码），
      同一台机器重开服务、重开页面，配置都还在；
   2) localStorage 只缓存「开关 / 地址 / 模型名」，用于打开页面瞬间回填，
      Key 永不进浏览器存储 —— 页面被拷到别的机器时，Key 不会跟着走。 */
const MODEL_CACHE_KEY = 'ri_model_form';

function modelField(id) { const el = $(id); return el ? el.value : ''; }
function modelForm() {
  return {
    enabled: !!($('modelEnabled') && $('modelEnabled').checked),
    base_url: modelField('modelBase').trim(),
    model: modelField('modelName').trim(),
    api_key: modelField('modelKey').trim(),
  };
}
function setModelNote(text, kind) {
  const el = $('modelNote');
  if (!el) return;
  el.textContent = text || '';
  el.className = 'model-note' + (kind ? ' ' + kind : '');
}
/* 顶栏状态点与按钮文案：让用户一眼看出「现在是模型在写还是模板在写」 */
function renderModelState(d) {
  const on = !!(d && d.active);
  const dot = $('modelDot'), label = $('modelState'), btn = $('modelBtn');
  if (dot) dot.className = 'model-dot ' + (on ? 'on' : 'off');
  if (label) label.textContent = on ? '模型 ' + (d.model || '已启用') : '模板作答';
  if (btn) btn.title = (d && d.state) || '配置模型作答（保存在本机）';
}
function modelNoteText(d) {
  const key = d.has_key ? 'Key ' + d.key_masked : '未保存 Key';
  const cache = d.cache ? '缓存 ' + d.cache.size + '/' + d.cache.max : '';
  return [d.state, key, cache].filter(Boolean).join(' ｜ ');
}
async function loadModelConfig() {
  // 先用本机缓存回填：接口慢或没起服务时，表格里填过的值也不会被清空
  let cached = null;
  try { cached = JSON.parse(localStorage.getItem(MODEL_CACHE_KEY) || 'null'); } catch (e) { cached = null; }
  if (cached) {
    if ($('modelBase')) $('modelBase').value = cached.base_url || '';
    if ($('modelName')) $('modelName').value = cached.model || '';
    if ($('modelEnabled')) $('modelEnabled').checked = !!cached.enabled;
  }
  try {
    const d = await api('/api/model-config');
    if (!cached) {
      if ($('modelBase')) $('modelBase').value = d.base_url || '';
      if ($('modelName')) $('modelName').value = d.model || '';
      if ($('modelEnabled')) $('modelEnabled').checked = !!d.enabled;
    }
    renderModelState(d);
    setModelNote(modelNoteText(d), d.active ? 'ok' : '');
    if ($('modelPath') && d.file) $('modelPath').textContent = d.file;
    if (d.editable === false) {
      // 环境变量优先或服务以模板模式启动时页面只读：避免「填了不生效」这种说不清的坑
      ['modelEnabled', 'modelBase', 'modelName', 'modelKey'].forEach(id => {
        const el = $(id); if (el) el.disabled = true;
      });
      const saveBtn = document.querySelector('.model-primary');
      if (saveBtn) saveBtn.disabled = true;
      if (d.locked) {
        setModelNote(d.state || '服务以模板模式启动，页面配置不生效', 'bad');
        return;
      }
      setModelNote('配置由环境变量指定，页面只读：' + (d.model || '') + ' ｜ ' +
        (d.has_key ? 'Key ' + d.key_masked : '未配置 Key'), 'ok');
    }
  } catch (e) {
    renderModelState(null);
    setModelNote('读取本机配置失败：' + e.message + '（可直接填写后保存）', 'bad');
  }
}
async function saveModel() {
  const form = modelForm();
  if (form.enabled && !form.base_url) form.base_url = 'https://api.openai.com/v1';
  if (form.enabled && !form.model) {
    setModelNote('请先填模型名，例如 gpt-4o-mini', 'bad');
    return;
  }
  setModelNote('正在保存…');
  try {
    const d = await api('/api/model-config', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(form)
    });
    try {
      localStorage.setItem(MODEL_CACHE_KEY, JSON.stringify({
        base_url: d.base_url, model: d.model, enabled: d.enabled
      }));
    } catch (e) { /* 隐私模式忽略 */ }
    if ($('modelKey')) $('modelKey').value = '';   // 保存后不再回显明文
    renderModelState(d);
    setModelNote((d.updated_at ? '已保存（' + d.updated_at + '）｜ ' : '') + modelNoteText(d),
      d.active ? 'ok' : 'bad');
  } catch (e) {
    setModelNote('保存失败：' + e.message, 'bad');
  }
}
async function testModel() {
  const form = modelForm();
  if (!form.model) { setModelNote('先填模型名再测试', 'bad'); return; }
  if (!form.base_url) form.base_url = 'https://api.openai.com/v1';
  setModelNote('正在测试连接…');
  try {
    const r = await api('/api/model-config/test', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(form)
    });
    setModelNote('连接正常（' + r.latency_ms + ' ms）' +
      (r.reply ? '：' + r.reply : '') + ' ｜ 别忘了点「保存」', 'ok');
  } catch (e) {
    setModelNote('连接失败：' + e.message, 'bad');
  }
}
async function clearAnswerCache() {
  try {
    const r = await api('/api/model-config/cache', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}'
    });
    setModelNote('已清空 ' + r.cleared + ' 条作答缓存', 'ok');
  } catch (e) {
    setModelNote('清缓存失败：' + e.message, 'bad');
  }
}
let modelLastFocus = null;
function openModelPanel() {
  const g = $('modelGate');
  if (!g) return;
  modelLastFocus = document.activeElement;
  g.style.display = 'flex';
  const card = g.querySelector('.model-card');
  if (card) card.focus({ preventScroll: true });
}
function closeModelPanel() {
  const g = $('modelGate');
  if (!g) return;
  g.style.display = 'none';
  const target = modelLastFocus && modelLastFocus !== document.body ? modelLastFocus : $('modelBtn');
  if (target && target.focus) target.focus({ preventScroll: true });
  modelLastFocus = null;
}

/* ---------- 提问 ---------- */
function renderQuick() {
  // 示例问题随身份切换；选中品类时把该品类的问题排到首位，上下文仍生效
  const base = ROLE_CONTRACT[state.role].samples;
  const qs = state.cat ? [state.cat + '的差评集中在哪些方面'].concat(base) : base;
  $('quick').innerHTML = qs.map(q => '<button onclick="quick(\'' + esc(q) + '\')">' +
    esc(q) + '</button>').join('');
}
function quick(q) { $('question').value = q; ask(); }

async function ask() {
  const q = $('question').value.trim();
  if (!q) return;
  state.askedCat = state.cat;
  state.askedAspect = state.aspect;
  $('question').value = '';
  const notice = $('chat').querySelector('.notice');
  if (notice) notice.remove();
  pushUser(q);
  const btn = $('askBtn');
  btn.disabled = true; btn.textContent = '查询中';
  // 过程提示：让用户知道正在做什么，而不是按钮灰了却没反馈
  const prog = document.createElement('div');
  prog.className = 'msg progress';
  prog.innerHTML = '<span class="prog-spin" aria-hidden="true"></span>' +
    '<span class="prog-text">正在检索指标表与评论库…</span>';
  $('chat').appendChild(prog); scrollChatToBottom();
  let step = 0;
  const timer = setInterval(() => {
    const t = prog.querySelector('.prog-text');
    if (t) t.textContent = (++step % 2)
      ? '正在核对数字与来源编号…' : '正在检索指标表与评论库…';
  }, 2200);
  try {
    const d = await api('/api/ask', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question: q, role: state.role })
    });
    prog.remove();
    pushAgent(d);
  } catch (e) {
    prog.remove();
    pushAgent({ answer: '请求未完成：' + e.message, tool_calls: [], evidence_ids: [],
      consistency: { check_pass: false } });
  } finally {
    clearInterval(timer);
    prog.remove();
    btn.disabled = false; btn.textContent = '查询';
  }
}

/* ---------- 启动 ---------- */
async function loadAll() {
  // 首屏骨架屏：接口返回前给一个加载占位，避免空白
  const chart = $('catChart');
  if (chart && !chart.innerHTML.trim()) {
    chart.innerHTML = '<div class="skeleton">' +
      Array.from({ length: 8 }, () => '<div class="sk-line"></div>').join('') + '</div>';
  }
  try {
    await loadCategories();
    if (state.cat) await selectCat(state.cat);
  } catch (e) {
    $('catChart').innerHTML = '<div class="empty"><div>数据加载失败：' + esc(e.message) + '</div>' +
      '<button class="text-btn empty-guide" onclick="loadAll()">重试加载</button></div>';
  }
}

window.addEventListener('load', () => {
  initTips();
  initRole();
  initRoleGate();
  resetChat();
  renderQuick();
  updateContext();
  loadModelConfig();            // 模型配置：本机缓存先回填，再以接口值为准
  const modelGate = $('modelGate');
  if (modelGate) {
    modelGate.addEventListener('keydown', e => {
      if (e.key === 'Escape') { e.preventDefault(); closeModelPanel(); }
    });
  }

  // 看板首屏不等洞察接口，避免画像 / 洞察稍慢时整页空白
  loadAll();

  window.__dashReady = loadAuxData().catch(e => {
    const badge = $('dataStatus');
    if (badge) { badge.textContent = '洞察数据未连接'; badge.classList.add('off'); }
    return e;
  });
  // KPI 卡点击下钻（事件委托 + 键盘可达）
  const kpiRow = $('kpiRow');
  kpiRow.addEventListener('click', e => {
    const card = e.target.closest('.kpi-click');
    if (card) kpiDrill(card.dataset.act, card.dataset.cat);
  });
  kpiRow.addEventListener('keydown', e => {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    const card = e.target.closest('.kpi-click');
    if (card) { e.preventDefault(); kpiDrill(card.dataset.act, card.dataset.cat); }
  });

  // 品类表格事件委托：点行选中品类（置信区间列等多列后不再靠内联 onclick）
  $('catTable').addEventListener('click', e => {
    const tr = e.target.closest('tr[data-cat]');
    if (tr) selectCat(tr.dataset.cat);
  });

  // 方面表格统一用事件委托：不依赖内联 onclick，浏览器拦截内联脚本时也能点
  const aspectHost = $('aspectTable');
  aspectHost.addEventListener('click', e => {
    const tr = e.target.closest('tr[data-cat][data-aspect]');
    if (!tr) return;
    selectAspect(tr.dataset.cat, tr.dataset.aspect).catch(err => {
      const box = $('evidenceList');
      if (box) box.innerHTML = '<div class="empty">原文加载失败：' + esc(err.message) + '</div>';
      goStage('evidence');
    });
  });

  // 洞察数据晚于首屏到达时，重算 KPI 让年度环比显示出来（categories 数据已缓存在 ALL_CATS）
  window.addEventListener('aux-ready', () => {
    if (window.ALL_CATS) renderKpi(window.ALL_CATS);
  });

  // 主导航 tab 支持左右方向键切换（可访问性）
  const navTabs = Array.from(document.querySelectorAll('.tab-btn'));
  navTabs.forEach((btn, i) => {
    btn.addEventListener('keydown', e => {
      if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
      e.preventDefault();
      const next = navTabs[(i + (e.key === 'ArrowRight' ? 1 : navTabs.length - 1)) % navTabs.length];
      next.focus();
      if (typeof switchTab === 'function') switchTab(next.id.replace('tabBtn-', ''));
    });
  });

  // 移动端底部抽屉：点面板标题栏展开/收起；仅 ≤680px 生效
  const qp = document.querySelector('.query-panel');
  if (qp) {
    const head = qp.querySelector('.module-head');
    if (head) {
      head.addEventListener('click', () => {
        if (window.matchMedia('(max-width:680px)').matches) {
          qp.classList.toggle('drawer-open');
        }
      });
    }
  }

  window.addEventListener('resize', () => { if (catChart) catChart.resize(); });
  document.addEventListener('keydown', trapDrawerTab);
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') {
      closeDrawer();
      if (qp) qp.classList.remove('drawer-open');
    }
  });
});
