// tests/js/filter_harness.js — 无第三方依赖的展厅内联 JS 交互测试（Node 22 最小 DOM mock）。
//
// 用法：node tests/js/filter_harness.js <path-to-index.html>
// 输出：一行 JSON 到 stdout：{ ok: bool, checks: [...], error?: ... }；全部通过 exit 0，否则 exit 1。
//
// 做的是：从构建产物的 HTML 里解析出卡片与筛选控件 → 用最小 DOM stub 执行页面真实的内联 <script> →
// 派发真实 click/change 事件 → 断言卡片可见性与高亮状态。不联网、不依赖 jsdom。
'use strict';
const fs = require('fs');

const htmlPath = process.argv[2];
if (!htmlPath) { console.error('用法: node tests/js/filter_harness.js <index.html>'); process.exit(2); }
const html = fs.readFileSync(htmlPath, 'utf8');

// ---------- 从 HTML 解析内联脚本 ----------
const scriptMatches = [...html.matchAll(/<script(?![^>]*\bid=)[^>]*>([\s\S]*?)<\/script>/g)];
if (!scriptMatches.length) { console.error('没有找到内联 <script>'); process.exit(2); }
const scriptCode = scriptMatches[scriptMatches.length - 1][1];
const detailData = (html.match(/<script id="detail-data" type="application\/json">([\s\S]*?)<\/script>/) || [])[1] || '{}';
// 页面声明的门槛（#grid[data-threshold]），用来独立算「冲刺开机」应该显示哪些卡
const gridThreshold = (html.match(/<div class="grid" id="grid" data-threshold="(\d+)"/) || [])[1];
const threshold = gridThreshold ? parseInt(gridThreshold, 10) : 50;

// ---------- 最小 DOM ----------
class ClassList {
  constructor(el) { this.el = el; this.set = new Set(); }
  add(c) { this.set.add(c); }
  remove(c) { this.set.delete(c); }
  contains(c) { return this.set.has(c); }
  toggle(c, force) {
    if (force === undefined) { force = !this.set.has(c); }
    if (force) this.set.add(c); else this.set.delete(c);
    return force;
  }
}
class El {
  constructor(tag, id, attrs) {
    this.tagName = (tag || 'div').toUpperCase();
    this.id = id || '';
    this.attrs = attrs || {};
    this.classList = new ClassList(this);
    this.style = {};
    this.children = [];
    this.parent = null;
    this.listeners = {};
    this.textContent = '';
    this.innerHTML = '';
    this.value = 'all';
    this.scrollTop = 0;
  }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  dispatch(type, ev) { (this.listeners[type] || []).forEach(fn => fn(ev || { target: this })); }
  appendChild(c) {
    if (c.parent) { const i = c.parent.children.indexOf(c); if (i >= 0) c.parent.children.splice(i, 1); }
    c.parent = this; this.children.push(c); return c;
  }
  querySelectorAll(sel) {
    const out = [];
    const want = sel.trim();
    const walk = (el) => {
      for (const c of el.children) {
        if (matches(c, want)) out.push(c);
        walk(c);
      }
    };
    walk(this);
    return out;
  }
  closest(sel) {
    let cur = this;
    while (cur) { if (matches(cur, sel)) return cur; cur = cur.parent; }
    return null;
  }
}
function matches(el, sel) {
  if (sel.startsWith('.')) return el.classList.contains(sel.slice(1));
  if (sel.startsWith('[') && sel.endsWith(']')) return sel.slice(1, -1) in el.attrs;
  return el.tagName.toLowerCase() === sel.toLowerCase();
}
function parseAttrs(tagText) {
  const attrs = {};
  const re = /([\w:-]+)="([^"]*)"/g;
  let m;
  while ((m = re.exec(tagText))) attrs[m[1]] = m[2];
  return attrs;
}

const byId = {};
function ensure(id, tag) {
  if (!byId[id]) byId[id] = new El(tag || 'div', id);
  return byId[id];
}

// cards
const grid = ensure('grid');
const cardRe = /<article class="card"([^>]*)>/g;
let m;
while ((m = cardRe.exec(html))) {
  const attrs = parseAttrs(m[1]);
  const card = new El('article', '', attrs);
  card.classList.add('card');
  // 取 data-id 作为身份
  card.id = attrs['data-id'] || '';
  grid.appendChild(card);
}

// filter pill containers
const rowRe = /<div class="filter-row" id="([^"]+)"[^>]*>([\s\S]*?)<\/div>/g;
while ((m = rowRe.exec(html))) {
  const box = ensure(m[1], 'div');
  const body = m[2];
  const pillRe = /<button class="([^"]*)" data-v="([^"]*)"[^>]*>/g;
  let pm;
  while ((pm = pillRe.exec(body))) {
    const pill = new El('button', '', { 'data-v': pm[2] });
    pm[1].split(/\s+/).filter(Boolean).forEach(c => pill.classList.add(c));
    // 第一行 <span class="lab"> 不算 pill；只取 class 含 pill 的按钮
    if (!pill.classList.contains('pill')) continue;
    box.appendChild(pill);
  }
}

['f-genre', 'f-sort', 'f-q', 'f-count', 'grid-empty', 'overlay', 'detail', 'detail-content', 'detail-close', 'cta-director'].forEach(id => ensure(id));
byId['detail-data'] = ensure('detail-data');
byId['detail-data'].textContent = detailData;
byId['detail-content'].innerHTML = '';

const document = {
  getElementById: (id) => byId[id] || null,
  addEventListener: () => {},
  body: { style: {} },
};

// ---------- 执行页面真实脚本 ----------
// 搜索有 120ms 防抖：把 setTimeout 换成「立刻执行」，结果与真实等待后一致且测试是同步的。
const fn = new Function('document', 'setTimeout', scriptCode);
fn(document, (cb) => { cb(); return 0; });

// ---------- 断言工具 ----------
const checks = [];
const visibleIds = () => byId['grid'].children.filter(c => !c.classList.contains('hide')).map(c => c.id);
const orderedIds = () => byId['grid'].children.map(c => c.id);
function click(containerId, value) {
  const box = byId[containerId];
  if (!box) throw new Error('缺容器 ' + containerId);
  const pill = box.children.find(p => p.getAttribute('data-v') === value);
  if (!pill) throw new Error(`容器 ${containerId} 里没有 data-v=${value} 的 pill`);
  box.dispatch('click', { target: pill });
  return pill;
}
function onPills(containerId) {
  return byId[containerId].children.filter(p => p.classList.contains('on')).map(p => p.getAttribute('data-v'));
}
function check(name, cond, detail) {
  checks.push({ name, ok: !!cond, detail: cond ? '' : (detail || '') });
}
function select(id, value) {
  const el = byId[id]; el.value = value; el.dispatch('change', { target: el });
}

const allIds = orderedIds();

// 1) 初始：全部可见
check('初始全部可见（5 张）', visibleIds().length === 5, visibleIds().join(','));

// 2) 点「难度:低」→ 只剩 003（B4 回归点：以前这里会全滤空）
click('f-diff', '低');
check('点难度:低 → 只剩 003', visibleIds().length === 1 && visibleIds()[0] === '003', visibleIds().join(','));
check('点难度:低 后高亮只在 f-diff 上', JSON.stringify(onPills('f-diff')) === '["低"]' && JSON.stringify(onPills('f-orient')) === '["all"]', `diff=${onPills('f-diff')} orient=${onPills('f-orient')}`);
check('画幅筛选没被污染（f-orient 仍是 all）', JSON.stringify(onPills('f-orient')) === '["all"]');
check('状态下拉/状态 pill 仍是 all', JSON.stringify(onPills('f-status')) === '["all"]');

// 3) 画幅选「竖屏」后再切难度：画幅不清空，两个条件叠加
click('f-diff', 'all');
click('f-orient', 'vertical');
check('画幅=竖屏 → 001,003,005', JSON.stringify(visibleIds().sort()) === JSON.stringify(['001', '003', '005']), visibleIds().join(','));
click('f-diff', '中');
check('竖屏 + 难度中 → 只剩 001', JSON.stringify(visibleIds()) === JSON.stringify(['001']), visibleIds().join(','));
check('竖屏选择仍保持高亮', JSON.stringify(onPills('f-orient')) === '["vertical"]', onPills('f-orient').join(','));
click('f-diff', '高');
check('竖屏 + 难度高 → 只剩 005', JSON.stringify(visibleIds()) === JSON.stringify(['005']), visibleIds().join(','));
click('f-orient', 'all');
click('f-diff', 'all');
check('重置后恢复 5 张', visibleIds().length === 5, visibleIds().join(','));

// 4) 状态筛选：用独立 oracle（读卡片 data-* 属性）对每种状态求期望，再与真实筛选结果比对
const cardsAll = byId['grid'].children;
const oracle = {
  all: () => cardsAll.map(c => c.id),
  sprint: () => cardsAll.filter(c => c.getAttribute('data-status') === 'sprint' || (+c.getAttribute('data-votes') >= threshold && ['collecting', 'dormant'].includes(c.getAttribute('data-status')))).map(c => c.id),
  collecting: () => cardsAll.filter(c => c.getAttribute('data-status') === 'collecting').map(c => c.id),
  claimed: () => cardsAll.filter(c => c.getAttribute('data-status') === 'claimed').map(c => c.id),
  recruiting: () => cardsAll.filter(c => c.getAttribute('data-rec') === '1').map(c => c.id),
  released: () => cardsAll.filter(c => c.getAttribute('data-released') === '1').map(c => c.id),
  dormant: () => cardsAll.filter(c => c.getAttribute('data-status') === 'dormant').map(c => c.id),
};
for (const st of Object.keys(oracle)) {
  click('f-status', st);
  const want = oracle[st]().slice().sort();
  const got = visibleIds().slice().sort();
  check(`状态筛选 ${st} 与 oracle 一致（${want.length} 张）`, JSON.stringify(want) === JSON.stringify(got), `want=${want} got=${got}`);
  const expectEmpty = want.length === 0 ? 'block' : 'none';
  check(`状态筛选 ${st} 空态提示正确`, byId['grid-empty'].style.display === expectEmpty, byId['grid-empty'].style.display);
}
click('f-status', 'all');

// 4b) 构造「冲刺开机」场景：把 002/005 的券提到门槛以上，004 标成已认领+招募中+已上映
//     期望值一律从卡片 data-* 用上面的 oracle 现算（离线构建与带快照构建都成立）
const card002 = cardsAll.find(c => c.id === '002');
const card005 = cardsAll.find(c => c.id === '005');
const card004 = cardsAll.find(c => c.id === '004');
card002.attrs['data-votes'] = String(threshold);
card002.attrs['data-status'] = 'collecting';           // 征集中但券够 → 算冲刺
card005.attrs['data-votes'] = String(threshold + 7);
card005.attrs['data-status'] = 'dormant';              // 休眠但券够 → 算冲刺
card004.attrs['data-status'] = 'claimed';              // 已认领 → 不算冲刺
card004.attrs['data-rec'] = '1';                       // 有活跃认领 → 招募导演命中
card004.attrs['data-released'] = '1';                  // 顺带测已上映筛选
card004.attrs['data-votes'] = String(threshold + 20);  // 已认领即便券超门槛也不能进冲刺
const same = (a, b) => JSON.stringify(a.slice().sort()) === JSON.stringify(b.slice().sort());
click('f-status', 'sprint');
let want = oracle.sprint();
check('冲刺开机（已认领 004 即便券超门槛也不进）', same(visibleIds(), want) && !visibleIds().includes('004') && visibleIds().includes('002') && visibleIds().includes('005'), `want=${want} got=${visibleIds()}`);
// 冲刺激活时把难度叠上去：门槛以上 + 难度中 → 应只剩 002（002 难度中；005 难度高）
click('f-diff', '中');
want = oracle.sprint().filter(id => { const c = cardsAll.find(x => x.id === id); return c.getAttribute('data-diff') === '中'; });
check('冲刺 + 难度中 → 只剩 002（难度与冲刺叠加）', same(visibleIds(), want) && visibleIds().includes('002') && !visibleIds().includes('005'), `want=${want} got=${visibleIds()}`);
click('f-diff', 'all');
click('f-orient', 'horizontal');
want = oracle.sprint().filter(id => cardsAll.find(x => x.id === id).getAttribute('data-orient') === 'horizontal');
check('冲刺 + 横屏 → 只剩横屏的冲刺卡', same(visibleIds(), want) && visibleIds().includes('002') && !visibleIds().includes('005'), `want=${want} got=${visibleIds()}`);
click('f-orient', 'all');
click('f-status', 'recruiting');
check('招募导演：只剩有活跃认领的 004', same(visibleIds(), oracle.recruiting()) && visibleIds().includes('004') && !visibleIds().includes('002'), visibleIds().join(','));
click('f-status', 'released');
check('已上映：只剩 004', same(visibleIds(), oracle.released()) && visibleIds().includes('004') && !visibleIds().includes('002'), visibleIds().join(','));
click('f-status', 'claimed');
check('已认领：只剩 004', same(visibleIds(), oracle.claimed()) && visibleIds().includes('004') && !visibleIds().includes('002'), visibleIds().join(','));
click('f-status', 'dormant');
check('休眠：只剩 005', same(visibleIds(), oracle.dormant()) && visibleIds().includes('005') && !visibleIds().includes('002'), visibleIds().join(','));
click('f-status', 'all');
// 还原，避免影响后面的排序/搜索断言
card002.attrs['data-votes'] = '0'; card002.attrs['data-status'] = 'collecting';
card005.attrs['data-votes'] = '0'; card005.attrs['data-status'] = 'collecting';
card004.attrs['data-status'] = 'collecting'; card004.attrs['data-rec'] = '0'; card004.attrs['data-released'] = '0'; card004.attrs['data-votes'] = '0';

// 5) 风格下拉
select('f-genre', '奇幻 / 轻悬疑');
check('风格=奇幻/轻悬疑 → 只剩 003', JSON.stringify(visibleIds()) === JSON.stringify(['003']), visibleIds().join(','));
select('f-genre', 'all');

// 6) 排序：默认 → 券数从高到低 / 时长
select('f-sort', 'dur-asc');
check('排序 时长短→长：30s 的 004,005 在前', JSON.stringify(orderedIds().slice(0, 2)) === JSON.stringify(['004', '005']), orderedIds().join(','));
select('f-sort', 'dur-desc');
check('排序 时长长→短：60s 的 001,002,003 在前', JSON.stringify(orderedIds().slice(0, 3)) === JSON.stringify(['001', '002', '003']), orderedIds().join(','));
select('f-sort', 'votes');
check('排序 券数（离线都为 0）→ 按编号', JSON.stringify(orderedIds()) === JSON.stringify(allIds), orderedIds().join(','));
select('f-sort', 'rank');

// 7) 搜索
const q = byId['f-q'];
q.value = '渡轮';
q.dispatch('input', { target: q });
check('搜索「渡轮」→ 只剩 002', JSON.stringify(visibleIds()) === JSON.stringify(['002']), visibleIds().join(','));
q.value = '盲人';
q.dispatch('input', { target: q });
check('搜索钩子里的「盲人」→ 只剩 001', JSON.stringify(visibleIds()) === JSON.stringify(['001']), visibleIds().join(','));
q.value = '';
q.dispatch('input', { target: q });
check('清空搜索 → 5 张', visibleIds().length === 5, visibleIds().join(','));

// 8) 详情面板：点「看分镜」打开 overlay 并写入对应详情 HTML
const openBtn = new El('button', '', { 'data-open': '001' });
openBtn.classList.add('btn'); openBtn.parent = grid;
grid.dispatch('click', { target: openBtn });
check('点 data-open=001 → 详情弹层打开并含标题', byId['overlay'].classList.contains('open') && byId['detail-content'].innerHTML.includes('雨的第七种写法'), byId['detail-content'].innerHTML.slice(0, 80));
byId['detail-close'].dispatch('click', {});
check('点关闭 → 弹层关闭', !byId['overlay'].classList.contains('open'));

// 9) 渲染出来的「当前筛选」说明
check('筛选计数存在', /显示 \d+ \/ \d+ 部/.test(byId['f-count'].textContent), byId['f-count'].textContent);

// ---------- 输出结果 ----------
const failed = checks.filter(c => !c.ok);
const result = { ok: failed.length === 0, total: checks.length, failed: failed.length, checks };
console.log(JSON.stringify(result));
process.exit(failed.length ? 1 : 0);
