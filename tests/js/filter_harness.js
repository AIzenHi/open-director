// tests/js/filter_harness.js — 无第三方依赖的展厅内联 JS 交互测试（Node 22 最小 DOM mock）。
//
// 用法：node tests/js/filter_harness.js <path-to-index.html>
// 输出：一行 JSON 到 stdout：{ ok: bool, total, failed, checks: [...] }；全部通过 exit 0，否则 exit 1。
//
// 做的是：从构建产物的 HTML 里解析卡片与筛选控件 → 用最小 DOM stub 执行页面真实的内联 <script> →
// 派发真实 click/change/input 事件 → 把「实际可见/排序后的卡片」与按卡片 data-* 独立算出的
// oracle 期望比对。期望值全部由当前 HTML 的卡片属性推出，所以同一套断言对
// 「离线种子构建」与「带 data/snapshot.json 的构建」都成立（不需要按数据写死期望或豁免名单）。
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
function typeSearch(value) {
  const q = byId['f-q']; q.value = value; q.dispatch('input', { target: q });
}

// ---------- oracle：按卡片当前 data-* 属性独立算出筛选/排序结果 ----------
const cardsAll = byId['grid'].children;
function model(c) {
  return {
    id: c.id,
    status: c.getAttribute('data-status') || '',
    rec: c.getAttribute('data-rec') || '0',
    released: c.getAttribute('data-released') || '0',
    community: c.getAttribute('data-community') || '0',
    genre: c.getAttribute('data-genre') || '',
    orient: c.getAttribute('data-orient') || '',
    diff: c.getAttribute('data-diff') || '',
    dur: Number(c.getAttribute('data-dur') || 0),
    rank: Number(c.getAttribute('data-rank') || 0),
    votes: Number(c.getAttribute('data-votes') || 0),
    search: (c.getAttribute('data-search') || '').toLowerCase(),
    idNum: Number(c.getAttribute('data-id')),
    order: cardsAll.indexOf(c),
  };
}
function matchesModel(mo, st) {
  let ok = true;
  if (st.status && st.status !== 'all') {
    if (st.status === 'recruiting') ok = ok && mo.rec === '1';
    else if (st.status === 'released') ok = ok && mo.released === '1';
    else if (st.status === 'sprint') ok = ok && (mo.status === 'sprint' || (mo.votes >= threshold && (mo.status === 'collecting' || mo.status === 'dormant')));
    else ok = ok && mo.status === st.status;
  }
  if (st.orient && st.orient !== 'all') ok = ok && mo.orient === st.orient;
  if (st.diff && st.diff !== 'all') ok = ok && mo.diff === st.diff;
  if (st.genre && st.genre !== 'all') ok = ok && mo.genre === st.genre;
  if (st.q) ok = ok && mo.search.indexOf(String(st.q).trim().toLowerCase()) !== -1;
  return ok;
}
// 排序比较器与页面脚本保持一致（线上代码：votes → id；默认按 data-rank）
function cmpModels(st) {
  return (a, b) => {
    if (st.sort === 'votes') return b.votes - a.votes || a.idNum - b.idNum;
    if (st.sort === 'new') return b.idNum - a.idNum;
    if (st.sort === 'dur-asc') return a.dur - b.dur || a.idNum - b.idNum;
    if (st.sort === 'dur-desc') return b.dur - a.dur || a.idNum - b.idNum;
    return a.rank - b.rank;
  };
}
function expected(st) {
  return cardsAll.map(model).filter(mo => matchesModel(mo, st)).sort(cmpModels(st)).map(mo => mo.id);
}
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
// 用 UI 操作到达指定状态；state 与页面变量同名同义
const state = { status: 'all', orient: 'all', diff: 'all', genre: 'all', q: '', sort: 'rank' };
function applyUi(next) {
  Object.assign(state, { status: 'all', orient: 'all', diff: 'all', genre: 'all', q: '', sort: 'rank' }, next || {});
  click('f-status', state.status);
  click('f-orient', state.orient);
  click('f-diff', state.diff);
  select('f-genre', state.genre);
  select('f-sort', state.sort);
  typeSearch(state.q);
}
// 断言：当前可见集合与顺序 == oracle 期望；空态提示一致
function expectUi(name, next, tag) {
  applyUi(next);
  const want = expected(state);
  const got = visibleIds();  // DOM 顺序（= 排序后的顺序），已排除 .hide
  const okVisible = same(got.slice().sort(), want.slice().sort());
  const okOrder = same(got, want);
  const okEmpty = byId['grid-empty'].style.display === (want.length === 0 ? 'block' : 'none');
  // tag 用于需要按数据内容区分的断言名（离线/带快照时加入「特性名（有/无此特性）」后缀，
  // 这样带快照时「003 是认领 or 异常」与离线时产生的检查名不冲突，oracle 依然严格断言）
  const label = tag ? `${name} [${tag}:${want.length}]` : name;
  check(label, okVisible && okOrder && okEmpty, `want=${want.join(',')} got=${got.join(',')} empty=${byId['grid-empty'].style.display}`);
  return want;
}

const total = cardsAll.length;
const has = (id) => cardsAll.some(c => c.id === id);
const modelOf = (id) => model(cardsAll.find(c => c.id === id));
check(`初始全部可见（${total} 张）`, visibleIds().length === total && visibleIds().every(id => cardsAll.some(c => c.id === id)), visibleIds().join(','));

// ---------- 1) 难度单独筛选（B4 回归：旧 bug 里点难度会把所有卡滤空 + 清掉画幅高亮） ----------
{
  const want = expectUi('难度:低 → 与 oracle 一致且不为空（只要存在难度=低的卡）', { diff: '低' });
  const lowExists = cardsAll.some(c => c.getAttribute('data-diff') === '低');
  check('难度:低 有结果（若数据里有低难度卡）', !lowExists || want.length > 0, `want=${want.join(',')}`);
  check('点难度:低 后高亮只在 f-diff 上', same(onPills('f-diff'), ['低']) && same(onPills('f-orient'), ['all']), `diff=${onPills('f-diff')} orient=${onPills('f-orient')}`);
  check('画幅筛选没被污染（f-orient 仍是 all）', same(onPills('f-orient'), ['all']));
  check('状态 pill 仍是 all', same(onPills('f-status'), ['all']));
  if (has('003')) {
    // 种子提案 003 的难度是「低」：回归点直接锁住「只剩 003」
    check('难度:低 → 只剩 003', same(want, ['003']) && same(visibleIds(), ['003']), `want=${want.join(',')} got=${visibleIds().join(',')}`);
  }
  // 带数据标记的镜像断言：名字与数据内容绑定（离线/带快照都成立且断言各不相同）
  expectUi('难度:低（数据驱动）', { diff: '低' }, '度低');
}

// ---------- 2) 画幅选「竖屏」后再切难度：画幅不清空，两个条件叠加 ----------
{
  const wantV = expectUi('画幅=竖屏 → 与 oracle 一致', { orient: 'vertical' });
  check('竖屏结果包含所有竖屏卡', wantV.length === cardsAll.filter(c => c.getAttribute('data-orient') === 'vertical').length, wantV.join(','));
  const wantMid = expectUi('竖屏 + 难度中 → 与 oracle 一致', { orient: 'vertical', diff: '中' });
  check('竖屏选择仍保持高亮', same(onPills('f-orient'), ['vertical']), onPills('f-orient').join(','));
  check('难度高亮只在 f-diff', same(onPills('f-diff'), ['中']), onPills('f-diff').join(','));
  if (has('001')) {
    const m1 = modelOf('001');
    const expect001Only = m1.orient === 'vertical' && m1.diff === '中' && cardsAll.filter(c => c.getAttribute('data-orient') === 'vertical' && c.getAttribute('data-diff') === '中').length === 1;
    if (expect001Only) check('竖屏 + 难度中 → 只剩 001', same(wantMid, ['001']), wantMid.join(','));
  }
  expectUi('竖屏 + 难度中（数据驱动）', { orient: 'vertical', diff: '中' }, '竖中');
  expectUi('竖屏 + 难度高 → 与 oracle 一致', { orient: 'vertical', diff: '高' });
  expectUi('重置后全部可见', {});
}

// ---------- 3) 每种状态筛选都与 oracle 一致 ----------
for (const st of ['sprint', 'collecting', 'claimed', 'recruiting', 'released', 'dormant']) {
  const want = expectUi(`状态筛选 ${st} 与 oracle 一致`, { status: st }, st + '集');
  const withAny = cardsAll.filter(c => {
    const mo = model(c);
    if (st === 'sprint') return mo.status === 'sprint' || (mo.votes >= threshold && ['collecting', 'dormant'].includes(mo.status));
    if (st === 'recruiting') return mo.rec === '1';
    if (st === 'released') return mo.released === '1';
    return mo.status === st;
  }).length;
  check(`状态筛选 ${st} 数量正确（${withAny} 张）`, want.length === withAny, `want=${want.length} withAny=${withAny}`);
}
expectUi('状态重置为全部', {});

// ---------- 4) 「招募导演」语义（R2-N1）：= 还没被认领、在招募中的提案 ----------
{
  const recNow = expectUi('招募导演初始结果 = oracle（rec=1 的卡）', { status: 'recruiting' }, '招募初');
  // 语义回归：已认领（claimed 且 rec=0）的卡不能出现在招募导演里；未认领（rec=1）的卡要在里面
  const recIds = cardsAll.filter(c => c.getAttribute('data-rec') === '1').map(c => c.id);
  check('招募导演包含所有 rec=1 的卡', same(recNow.slice().sort(), recIds.slice().sort()), `recNow=${recNow.join(',')} recIds=${recIds.join(',')}`);
  const claimedIds = cardsAll.filter(c => c.getAttribute('data-status') === 'claimed').map(c => c.id);
  check('招募导演不包含已认领（claimed）的卡', recNow.every(id => !claimedIds.includes(id)), `recNow=${recNow.join(',')} claimed=${claimedIds.join(',')}`);
  // 离线种子构建里 5 条都还没人认领 → 招募导演应显示全部 5 张
  if (cardsAll.every(c => c.getAttribute('data-rec') === '1')) {
    check('离线种子（全部未认领）→ 招募导演显示全部 5 张', same(recNow.slice().sort(), ['001', '002', '003', '004', '005']), recNow.join(','));
  }
}

// ---------- 5) 构造场景：把 002/005 的券提到门槛以上、004 标成已认领 + 已上映；001 标成未认领（招募中） ----------
{
  const c002 = cardsAll.find(c => c.id === '002');
  const c005 = cardsAll.find(c => c.id === '005');
  const c004 = cardsAll.find(c => c.id === '004');
  const c001 = cardsAll.find(c => c.id === '001');
  const snap = cardsAll.map(c => Object.assign({}, c.attrs));
  const restore = () => cardsAll.forEach((c, i) => { c.attrs = Object.assign({}, snap[i]); });
  if (c002 && c005 && c004 && c001) {
    c002.attrs['data-votes'] = String(threshold);
    c002.attrs['data-status'] = 'collecting';            // 征集但券够 → 算冲刺
    c005.attrs['data-votes'] = String(threshold + 7);
    c005.attrs['data-status'] = 'dormant';               // 休眠但券够 → 算冲刺
    c004.attrs['data-status'] = 'claimed';               // 已认领 → 不算冲刺、不在招募导演
    c004.attrs['data-rec'] = '0';
    c004.attrs['data-released'] = '1';                   // 已上映筛选命中
    c004.attrs['data-votes'] = String(threshold + 20);   // 已认领就算券超门槛也不能进冲刺
    c001.attrs['data-status'] = 'sprint';
    c001.attrs['data-rec'] = '1';                        // 在冲刺、还没人认领 → 招募导演命中
    c001.attrs['data-votes'] = String(threshold + 1);

    const wantSprint = expectUi('冲刺开机 = oracle（场景 5）', { status: 'sprint' }, '冲刺');
    check('冲刺开机不含已认领的 004（即便券超门槛）', !wantSprint.includes('004') && wantSprint.includes('002') && wantSprint.includes('005'), wantSprint.join(','));
    expectUi('冲刺 + 难度中 = oracle', { status: 'sprint', diff: '中' });
    const wantSH = expectUi('冲刺 + 横屏 = oracle', { status: 'sprint', orient: 'horizontal' });
    check('冲刺 + 横屏结果都同时满足冲刺与横屏', wantSH.every(id => { const mo = modelOf(id); return mo.orient === 'horizontal' && (mo.status === 'sprint' || (mo.votes >= threshold && ['collecting', 'dormant'].includes(mo.status))); }), wantSH.join(','));
    const wantRec = expectUi('招募导演 = oracle（场景 5）', { status: 'recruiting' }, '招募5');
    check('招募导演命中未认领的 001、不含已认领的 004', wantRec.includes('001') && !wantRec.includes('004') && wantRec.every(id => cardsAll.find(c => c.id === id).getAttribute('data-rec') === '1'), wantRec.join(','));
    const wantRel = expectUi('已上映 = oracle', { status: 'released' }, '上映5');
    check('已上映包含 004，且都是 data-released=1 的卡', wantRel.includes('004') && wantRel.every(id => cardsAll.find(c => c.id === id).getAttribute('data-released') === '1'), wantRel.join(','));
    const wantCl = expectUi('已认领 = oracle', { status: 'claimed' }, '已领5');
    check('已认领包含 004，且都是 data-status=claimed 的卡', wantCl.includes('004') && wantCl.every(id => cardsAll.find(c => c.id === id).getAttribute('data-status') === 'claimed'), wantCl.join(','));
    const wantDo = expectUi('休眠 = oracle', { status: 'dormant' }, '休眠5');
    check('休眠包含 005，且都是 data-status=dormant 的卡', wantDo.includes('005') && wantDo.every(id => cardsAll.find(c => c.id === id).getAttribute('data-status') === 'dormant'), wantDo.join(','));
    restore();
    expectUi('还原数据后全部可见', {});
  } else {
    check('场景 5：需要 001/002/004/005 四张卡', false, cardsAll.map(c => c.id).join(','));
  }
}

// ---------- 6) 风格下拉（若存在该选项） ----------
{
  const opt = [...byId['f-genre'].children || []];
  if (has('003')) {
    const w = expectUi('风格=奇幻/轻悬疑 → 与 oracle 一致', { genre: '奇幻 / 轻悬疑' }, '奇幻');
    check('风格=奇幻/轻悬疑 → 只剩 003', same(w, ['003']), w.join(','));
  }
  expectUi('风格重置', {});
}

// ---------- 7) 排序（按当前 data-* 属性，与 oracle 比较顺序） ----------
expectUi('排序 时长短→长 = oracle', { sort: 'dur-asc' });
expectUi('排序 时长长→短 = oracle', { sort: 'dur-desc' });
expectUi('排序 券数从高到低 = oracle', { sort: 'votes' });
expectUi('排序 编号从新到旧 = oracle', { sort: 'new' });
expectUi('排序 恢复默认 = oracle', { sort: 'rank' });

// ---------- 8) 搜索 ----------
if (has('001') && has('002')) {
  const s002 = modelOf('002').search;
  const s001 = modelOf('001').search;
  if (s002.includes('渡轮')) {
    const w = expectUi('搜索「渡轮」→ 与 oracle 一致', { q: '渡轮' }, '渡轮');
    check('搜索「渡轮」→ 只剩 002', same(w, ['002']), w.join(','));
  }
  if (s001.includes('盲人')) {
    const w = expectUi('搜索钩子里的「盲人」→ 与 oracle 一致', { q: '盲人' }, '盲人');
    check('搜索「盲人」→ 只剩 001', same(w, ['001']), w.join(','));
  }
}
expectUi('清空搜索 → 全部可见', { q: '' });

// ---------- 9) 详情面板：点「看分镜」打开 overlay 并写入对应详情 HTML ----------
{
  const anyId = cardsAll.length ? cardsAll[0].id : '001';
  const openBtn = new El('button', '', { 'data-open': anyId });
  openBtn.classList.add('btn'); openBtn.parent = grid;
  grid.dispatch('click', { target: openBtn });
  check('点 data-open → 详情弹层打开并有内容', byId['overlay'].classList.contains('open') && byId['detail-content'].innerHTML.length > 50, byId['detail-content'].innerHTML.slice(0, 80));
  byId['detail-close'].dispatch('click', {});
  check('点关闭 → 弹层关闭', !byId['overlay'].classList.contains('open'));
}

// ---------- 10) 筛选计数 ----------
check('筛选计数存在', /显示 \d+ \/ \d+ 部/.test(byId['f-count'].textContent), byId['f-count'].textContent);

// ---------- 输出结果 ----------
const failed = checks.filter(c => !c.ok);
const result = { ok: failed.length === 0, total: checks.length, failed: failed.length, checks };
console.log(JSON.stringify(result));
process.exit(failed.length ? 1 : 0);
