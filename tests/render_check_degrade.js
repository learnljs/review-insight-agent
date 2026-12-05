/* 降级回答的页面标识自检（T10）。
 *
 * 为什么单独写：任务卡要求「降级回答在页面上有明确标识，不冒充有证据」。
 * 用浏览器截图只能证明「这一刻长这样」，换个环境就说不清；这里改成确定性断言：
 * 把 web/app.js 载入最小 DOM 桩，直接调 renderAnswer()，检查三类输出差别。
 *
 * 断言：
 *  1) degraded=true 时，HTML 里有降级横幅，且不出现「评论证据」区块（不冒充有证据）；
 *  2) 后端加的说明句「（本回答仅含指标…」不会在正文里重复出现（横幅已经说了）；
 *  3) 正常回答（有编号）时不出现降级横幅。
 *
 * 运行：node tests/render_check_degrade.js   （退出码 0 表示通过）
 */
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const REPO = path.resolve(__dirname, '..');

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
const win = {
  INSIGHT_DATA: null, PROFILE_DATA: null, addEventListener() {},
  localStorage: { getItem() { return null; }, setItem() {} },
  matchMedia() { return { matches: false, addEventListener() {} }; },
};
Object.assign(global, {
  window: win, document: doc,
  echarts: { init() { return { setOption() {}, resize() {}, dispose() {}, on() {}, getDataURL() { return ''; } }; },
             graphic: { LinearGradient: function () {} } },
  setTimeout: (f) => { try { f(); } catch (e) {} return 0; },
  requestAnimationFrame: (f) => { try { f(0); } catch (e) {} return 0; },
});
for (const k of ['navigator', 'localStorage']) {
  const v = k === 'navigator' ? { userAgent: 'node' } : win.localStorage;
  try { Object.defineProperty(global, k, { value: v, configurable: true, writable: true }); } catch (e) {}
}
vm.createContext(global);
vm.runInContext(fs.readFileSync(path.join(REPO, 'web/app.js'), 'utf8'), global, { filename: 'app.js' });

const has = (s, t) => s.indexOf(t) >= 0;
let bad = 0;
const check = (name, ok) => {
  console.log((ok ? '  [OK] ' : '  [FAIL] ') + name);
  if (!ok) bad++;
};

// 1) 降级：只有指标、没有编号
const degraded = global.renderAnswer({
  degraded: true,
  rejected: false,
  metrics: [],
  answer: '（本回答仅含指标，暂无可回查的原文证据）\n根据指标表与评论证据：\n' +
          '- 机票/充值/票务/虚拟：共123条，差评率0.0455',
});
check('降级回答出现降级横幅', has(degraded, 'ans-degrade') && has(degraded, '降级输出'));
check('降级回答没有「评论证据」区块', !has(degraded, '评论证据'));
check('后端说明句不在正文重复', !has(degraded, '（本回答仅含指标'));
check('降级的指标行仍然展示', has(degraded, '机票/充值/票务/虚拟'));

// 2) 正常：有编号
const normal = global.renderAnswer({
  degraded: false,
  rejected: false,
  metrics: [],
  answer: '根据指标表与评论证据：\n- 手机/数码：共46518条，差评率0.0721\n\n' +
          '评论原话：\n- [yf_amazon:1:2]（1星/负面）：电池不行',
});
check('正常回答不出现降级横幅', !has(normal, 'ans-degrade'));
check('正常回答出现「评论证据」区块', has(normal, '评论证据'));
check('正常回答保留编号 chip', has(normal, 'yf_amazon:1:2'));

// 3) 拒答：不应出现降级横幅
const refused = global.renderAnswer({
  degraded: false, rejected: true, metrics: [],
  answer: '拒答：评论库没有召回到相关证据，指标表也没有对应数字，不编造结论。',
});
check('拒答走红色拒答样式', has(refused, 'ans-reject') && !has(refused, 'ans-degrade'));

console.log(bad === 0 ? '\n降级标识自检通过：三类回答在页面上可区分' : `\n降级标识自检失败：${bad} 项不符`);
process.exit(bad === 0 ? 0 : 1);
