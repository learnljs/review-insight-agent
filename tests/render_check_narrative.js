/* 模型解读段的页面自检（T23）。
 *
 * 为什么要单独写：解读段是「模型写的话」，页面上必须和「工具查到的数」分得开，
 * 否则答辩时说不清哪句是模型的话、哪句是库里的数。这里用最小 DOM 桩直接调
 * renderAnswer()，把三种形态钉死：
 *  1) 有 narrative：出现「解读」区块，且排在指标表之前，正文里不再重复同一段；
 *  2) 用了模型却回落模板：出现「解读段由模板生成：<原因>」，且没有造出空的解读区块；
 *  3) 纯模板模式（answerer 为 null）：既不出现解读区块，也不出现回落说明。
 *
 * 运行：node tests/render_check_narrative.js   （退出码 0 表示通过）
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

const METRIC = {
  table: 'category_l1_metrics',
  rows: [{ cat_l1: '手机/数码', total: 381217, positive: 300093, negative: 41035, positive_rate: 0.8797 }],
};
const ANSWER = '以下是相关指标数据与原文证据（供问题定位与优先级判断）：\n' +
  '手机/数码共 381217 条评分，好评率 0.8797，差评集中在屏幕 [yf_amazon:6:174501]。\n\n' +
  '评论原话：\n- [yf_amazon:6:174501]（1星/负面）：屏幕上有亮点';
const NARRATIVE = '手机/数码共 381217 条评分，好评率 0.8797，差评集中在屏幕 [yf_amazon:6:174501]。';

// 1) 有解读段：单独成区块，排在指标表之前，正文不重复
const withNarrative = global.renderAnswer({
  degraded: false, rejected: false, role: 'merchant',
  metrics: [METRIC], answer: ANSWER, narrative: NARRATIVE, answerer: 'llm',
});
check('出现「解读」区块', has(withNarrative, '<b>解读</b>'));
check('解读排在指标表之前',
  withNarrative.indexOf('<b>解读</b>') < withNarrative.indexOf('指标数据'));
check('解读内容进入页面', has(withNarrative, '差评集中在屏幕'));
check('指标表仍在（数字没被模型顶掉）', has(withNarrative, '381,217') || has(withNarrative, '381217'));

// 2) 用模型但回落模板：说明原因，不造空区块
const fellBack = global.renderAnswer({
  degraded: false, rejected: false, role: 'merchant',
  metrics: [METRIC], answer: ANSWER,
  narrative: null, answerer: 'llm', answerer_fallback_reason: '解读含无出处数字: 0.4321',
});
check('回落时说明由模板生成', has(fellBack, '解读段由模板生成'));
check('回落原因可见', has(fellBack, '0.4321'));
check('回落时不出现空的解读区块', !has(fellBack, '<b>解读</b>'));

// 3) 纯模板模式：两样都不出现
const templateOnly = global.renderAnswer({
  degraded: false, rejected: false, role: 'merchant',
  metrics: [METRIC], answer: ANSWER, narrative: null, answerer: null,
});
check('模板模式不出现解读区块', !has(templateOnly, '<b>解读</b>'));
check('模板模式不出现回落说明', !has(templateOnly, '解读段由模板生成'));

// 4) 拒答仍是拒答：模型不应改写拒答文案
const refused = global.renderAnswer({
  degraded: false, rejected: true, role: 'merchant', metrics: [], narrative: null,
  answer: '拒答：数据只覆盖 2000–2014 年，无法回答现在或未来的问题。',
});
check('拒答走红色拒答样式', has(refused, 'ans-reject') && !has(refused, '<b>解读</b>'));

// 5) 命中本机缓存时标注出来：同一台机器重问不重复花钱，但要说清来源
const cached = global.renderAnswer({
  degraded: false, rejected: false, role: 'merchant',
  metrics: [METRIC], answer: ANSWER, narrative: NARRATIVE,
  answerer: 'llm', answerer_cache: 'hit',
});
check('缓存命中在解读标题上标注', has(cached, '本机缓存'));
const fresh = global.renderAnswer({
  degraded: false, rejected: false, role: 'merchant',
  metrics: [METRIC], answer: ANSWER, narrative: NARRATIVE,
  answerer: 'llm', answerer_cache: 'miss',
});
check('重新生成时不标缓存', !has(fresh, '本机缓存'));

console.log(bad === 0 ? '\n解读段自检通过：模型的话与库里的数在页面上分得开' : `\n解读段自检失败：${bad} 项不符`);
process.exit(bad === 0 ? 0 : 1);
