/* 页面渲染自检：证明「数据变 → 页面文字变」，而不是数字躺在模板里。
 *
 * 做法：把 scripts/build_standalone_page.py 里的内联 JS 抽出来，在最小 DOM 桩上
 * 执行 initInsights()，先按真实数据渲染一次，再把几个值改掉渲染第二次，
 * 比对两次渲染出的 HTML 文字。
 *
 * 运行：node tests/render_check_insight.js      （需要 node；退出码 0 表示通过）
 * 依赖：outputs/large/query/insight_cache.json（服务端缓存；没有就先起一次服务）
 *
 * 2026-12-05 加这一条，是因为 T04 改造时出现过「新增变量与既有变量同名」导致整页
 * 语法错误白屏的情况——只看 Python 构建成功完全发现不了。
 */
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const REPO = path.resolve(__dirname, '..');
const src = fs.readFileSync(path.join(REPO, 'scripts/build_standalone_page.py'), 'utf8');
const start = src.indexOf('EXTRA_JS = r"""') + 'EXTRA_JS = r"""'.length;
const end = src.indexOf('\n"""', start);
const pageJs = src.slice(start, end);

function makeEl() {
  return {
    innerHTML: '', textContent: '', value: '', title: '', style: {}, dataset: {},
    children: [], classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
    appendChild() {}, addEventListener() {}, setAttribute() {}, removeAttribute() {},
    getAttribute() { return null; }, focus() {}, scrollTop: 0, scrollHeight: 0,
    querySelector() { return makeEl(); }, querySelectorAll() { return []; },
    getBoundingClientRect() { return { width: 640, height: 320 }; },
    parentElement: null,
  };
}
const els = new Map();
const doc = {
  getElementById(id) { if (!els.has(id)) els.set(id, makeEl()); return els.get(id); },
  createElement() { return makeEl(); },
  querySelector() { return makeEl(); }, querySelectorAll() { return []; },
  addEventListener() {}, body: makeEl(), documentElement: makeEl(),
};
const echarts = {
  init() { return { setOption() {}, resize() {}, dispose() {}, on() {}, getDataURL() { return ''; } }; },
  graphic: { LinearGradient: function () {} },
};
const win = {
  INSIGHT_DATA: null, PROFILE_DATA: null, addEventListener() {},
  localStorage: { getItem() { return null; }, setItem() {} },
  matchMedia() { return { matches: false, addEventListener() {} }; },
};
Object.assign(global, {
  window: win, document: doc, echarts,
  setTimeout: (f) => { try { f(); } catch (e) {} return 0; },
  requestAnimationFrame: (f) => { try { f(0); } catch (e) {} return 0; },
});
// node 21+ 自带只读的 navigator / localStorage，直接赋值会抛错，用 defineProperty 覆盖
const softGlobals = { navigator: { userAgent: 'node' }, localStorage: win.localStorage };
for (const k of Object.keys(softGlobals)) {
  try {
    Object.defineProperty(global, k, { value: softGlobals[k], configurable: true, writable: true });
  } catch (e) { /* 老版本 node 直接赋值即可，失败也无所谓 */ }
}
vm.createContext(global);
vm.runInContext(fs.readFileSync(path.join(REPO, 'web/app.js'), 'utf8'), global, { filename: 'app.js' });
vm.runInContext(pageJs, global, { filename: 'page.js' });

const cacheFile = path.join(REPO, 'outputs/large/query/insight_cache.json');
if (!fs.existsSync(cacheFile)) {
  console.error('缺少', cacheFile, '——先启动一次服务让它生成缓存');
  process.exit(2);
}
const D = JSON.parse(fs.readFileSync(cacheFile, 'utf8')).payload;

function renderWith(data) {
  win.INSIGHT_DATA = JSON.parse(JSON.stringify(data));
  els.delete('insightHost');
  global.initInsights();
  return els.get('insightHost').innerHTML;
}

const before = renderWith(D);
const M = JSON.parse(JSON.stringify(D));
M.category_pain.find(x => x.cat === '手机/数码').items[0].bad_rate = 0.5000;
M.activity.find(x => x.band === '只评1条').avg_rating = 3.111;
M.l3_worst[0].bad_rate = 0.9999;
const after = renderWith(M);

const has = (s, t) => s.indexOf(t) >= 0;
const baseRate = D.category_pain.find(x => x.cat === '手机/数码').items[0].bad_rate;
const checks = [
  ['改前渲染出手机/数码的差评率', has(before, (baseRate * 100).toFixed(1) + '%')],
  ['改数据后同一句变成 50.0%', has(after, '50.0%')],
  ['改后不再出现原值', !has(after, (baseRate * 100).toFixed(1) + '%')],
  ['改前渲染出 4.096 星', has(before, '4.096 星')],
  ['改数据后变成 3.111 星', has(after, '3.111 星')],
  ['改前渲染出最差三级类目 18.70%', has(before, '18.70%')],
  ['改数据后变成 99.99%', has(after, '99.99%')],
];
let bad = 0;
for (const [name, ok] of checks) {
  console.log((ok ? '  [OK] ' : '  [FAIL] ') + name);
  if (!ok) bad++;
}
console.log(bad === 0 ? '\n渲染自检通过：页面文字随数据变动' : `\n渲染自检失败：${bad} 项不符`);
process.exit(bad === 0 ? 0 : 1);
