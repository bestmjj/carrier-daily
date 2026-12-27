"""浏览器管理页（单文件内联 CSS/JS，无外部静态资源；腾讯验证码挂件按需从官方 CDN 加载）。"""

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex, nofollow">
<title>运营商每日签到 · 管理台</title>
<script src="https://turing.captcha.qcloud.com/TJCaptcha.js"></script>
<style>
  :root {
    --bg: #f2f4f8;
    --card: #ffffff;
    --text: #101828;
    --muted: #667085;
    --line: #eaecf0;
    --field: #f8fafc;
    --accent: #2563eb;
    --ok-bg: #ecfdf3; --ok-fg: #067647;
    --warn-bg: #fff6ed; --warn-fg: #b54708;
    --danger: #d92d20;
    --unicom: #e60012;
    --mobile: #146cbf;
    --radius: 16px;
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; }
  body {
    background: var(--bg);
    color: var(--text);
    font: 14px/1.55 -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
    -webkit-font-smoothing: antialiased;
    min-height: 100vh;
  }
  .wrap { max-width: 880px; margin: 0 auto; padding: 28px 16px 48px; }
  header { display: flex; flex-wrap: wrap; align-items: flex-end; justify-content: space-between; gap: 10px 16px; margin-bottom: 18px; }
  .brand { display: flex; align-items: center; gap: 10px; }
  .brand .logo { width: 38px; height: 38px; border-radius: 11px; background: linear-gradient(135deg, #2563eb, #0ea5e9); color: #fff; display: grid; place-items: center; font-size: 19px; box-shadow: 0 6px 14px rgba(37,99,235,.28); }
  .brand h1 { font-size: 21px; font-weight: 700; margin: 0; letter-spacing: .2px; }
  .brand .ver { font-size: 12px; color: var(--muted); background: #e9edf5; border-radius: 999px; padding: 1px 8px; }
  .sub { color: var(--muted); font-size: 13px; margin: 6px 0 0; }
  .meta { color: var(--muted); font-size: 12.5px; text-align: right; }
  .meta b { color: var(--text); font-weight: 600; }

  .toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin-bottom: 16px; }
  .btn {
    appearance: none; border: 1px solid transparent; border-radius: 10px;
    padding: 9px 16px; font-size: 13.5px; font-weight: 600; cursor: pointer;
    background: var(--accent); color: #fff; transition: filter .15s, background .15s, border-color .15s;
    font-family: inherit; white-space: nowrap;
  }
  .btn:hover { filter: brightness(1.06); }
  .btn:disabled { opacity: .5; cursor: not-allowed; filter: none; }
  .btn.ghost { background: #fff; color: var(--text); border-color: #d0d5dd; }
  .btn.ghost:hover { background: #f9fafb; filter: none; }
  .btn.sm { padding: 6px 12px; font-size: 12.5px; border-radius: 8px; }
  .btn.danger { background: #fff; color: var(--danger); border-color: #fda29b; }
  .btn.danger:hover { background: #fef3f2; filter: none; }
  .btn.prov-unicom { background: var(--unicom); }
  .btn.prov-mobile { background: var(--mobile); }
  .action-msg { font-size: 12.5px; color: var(--muted); white-space: pre-wrap; flex: 1 1 240px; min-width: 0; }

  .card {
    background: var(--card); border-radius: var(--radius); padding: 20px;
    box-shadow: 0 1px 2px rgba(16,24,40,.05), 0 10px 28px rgba(16,24,40,.06);
    margin-bottom: 18px; border-top: 4px solid var(--accent);
  }
  .card.unicom { border-top-color: var(--unicom); }
  .card.mobile { border-top-color: var(--mobile); }
  .card-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 10px; margin-bottom: 4px; }
  .card-head .name { font-size: 17px; font-weight: 700; }
  .pill { font-size: 11.5px; font-weight: 600; border-radius: 999px; padding: 2px 9px; background: #eef2f7; color: #344054; }
  .card.unicom .pill { background: #fee4e2; color: #b42318; }
  .card.mobile .pill { background: #dbeafe; color: #175cd3; }
  .card .desc { color: var(--muted); font-size: 12.5px; margin: 0 0 14px; }

  .addbox { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; background: var(--field); border: 1px solid var(--line); border-radius: 12px; padding: 10px; margin-bottom: 14px; }
  .addbox input {
    font: inherit; border: 1px solid #d0d5dd; border-radius: 9px; padding: 8px 11px; background: #fff; color: var(--text); outline: none; min-width: 0;
  }
  .addbox input:focus { border-color: var(--accent); box-shadow: 0 0 0 3px rgba(37,99,235,.14); }
  .addbox input.mobile { flex: 1 1 150px; max-width: 200px; letter-spacing: .5px; }
  .addbox input.nick { flex: 1 1 110px; max-width: 170px; }
  .addbox .hint { font-size: 12px; color: var(--muted); flex: 1 1 100%; padding-left: 2px; }

  .table-wrap { overflow-x: auto; margin: 0 -4px; }
  table { width: 100%; border-collapse: collapse; min-width: 540px; }
  th { text-align: left; font-size: 12px; font-weight: 600; color: var(--muted); padding: 6px 10px 8px; border-bottom: 1px solid var(--line); white-space: nowrap; }
  td { padding: 11px 10px; border-bottom: 1px solid #f2f4f7; vertical-align: middle; }
  tr:last-child td { border-bottom: none; }
  td.mono { font-variant-numeric: tabular-nums; font-weight: 600; white-space: nowrap; }
  td.nick { color: #475467; max-width: 140px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  td.time { color: var(--muted); font-size: 12.5px; white-space: nowrap; }
  td.ops { white-space: nowrap; text-align: right; }
  td.ops .btn + .btn { margin-left: 6px; }
  .badge { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; font-weight: 600; border-radius: 999px; padding: 3px 10px; white-space: nowrap; }
  .badge.ok { background: var(--ok-bg); color: var(--ok-fg); }
  .badge.no { background: var(--warn-bg); color: var(--warn-fg); }
  .badge.paused { background: #eef2f7; color: #475467; margin-left: 5px; }
  .badge .dot { width: 6px; height: 6px; border-radius: 50%; background: currentColor; }
  .tag-env { font-size: 11px; color: var(--muted); border: 1px solid var(--line); border-radius: 6px; padding: 0 5px; margin-left: 6px; vertical-align: 1px; }
  .tag-app { font-size: 11px; color: #175cd3; background: #dbeafe; border-radius: 6px; padding: 0 5px; margin-left: 5px; vertical-align: 1px; font-weight: 600; }
  .tag-risk { font-size: 11px; color: #b42318; background: #fee4e2; border-radius: 6px; padding: 0 5px; margin-left: 5px; vertical-align: 1px; font-weight: 600; }
  .empty { color: var(--muted); font-size: 13px; padding: 18px 6px 8px; text-align: center; }

  /* 运行日志 */
  .card.logs { border-top-color: #64748b; }
  .log-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px 10px; }
  .log-head .card-head { margin-bottom: 0; }
  .log-tools { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
  .log-tools select {
    font: inherit; font-size: 13px; border: 1px solid #d0d5dd; border-radius: 9px;
    padding: 6px 10px; background: #fff; color: var(--text); outline: none;
  }
  .logview {
    margin: 12px 0 0; background: #0f172a; color: #e2e8f0; border-radius: 12px;
    padding: 12px 14px; font: 12px/1.7 ui-monospace, SFMono-Regular, Menlo, Consolas, "Courier New", monospace;
    max-height: 380px; overflow: auto; white-space: pre-wrap; word-break: break-word;
  }

  footer { color: #98a2b3; font-size: 12px; text-align: center; margin-top: 8px; line-height: 1.8; }

  /* Modal */
  .overlay { position: fixed; inset: 0; background: rgba(16,24,40,.48); display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 50; backdrop-filter: blur(2px); }
  .overlay.hidden { display: none; }
  .modal { background: #fff; border-radius: 18px; width: 100%; max-width: 400px; padding: 22px; box-shadow: 0 24px 60px rgba(16,24,40,.28); }
  .modal h2 { font-size: 16.5px; margin: 0 0 4px; }
  .modal .who { color: var(--muted); font-size: 13px; margin-bottom: 14px; }
  .modal .who b { color: var(--text); letter-spacing: .5px; }
  .modal .status { font-size: 13px; color: #475467; background: var(--field); border: 1px solid var(--line); border-radius: 10px; padding: 9px 11px; margin-bottom: 13px; min-height: 40px; white-space: pre-wrap; }
  .modal .status.err { color: var(--danger); background: #fef3f2; border-color: #fecdca; }
  .modal .status.ok { color: var(--ok-fg); background: var(--ok-bg); border-color: #abefc6; }
  .code-row { display: flex; gap: 8px; margin-bottom: 12px; }
  .code-row input { flex: 1; font: inherit; font-size: 20px; letter-spacing: 8px; text-align: center; border: 1px solid #d0d5dd; border-radius: 10px; padding: 8px 6px; outline: none; min-width: 0; font-variant-numeric: tabular-nums; }
  .code-row input:focus { border-color: var(--accent); box-shadow: 0 0 0 3px rgba(37,99,235,.14); }
  .code-row input:disabled { background: #f2f4f7; color: #98a2b3; letter-spacing: 1px; font-size: 14px; cursor: not-allowed; }
  .modal .actions { display: flex; gap: 8px; justify-content: flex-end; margin-top: 6px; }
  .captcha-box { margin: 2px 0 12px; border: 1px solid var(--line); border-radius: 10px; overflow: hidden; background: #fff; }
  .captcha-box iframe { display: block; width: 100%; height: 300px; border: 0; }
  .hidden { display: none !important; }

  #toast { position: fixed; left: 50%; bottom: 28px; transform: translate(-50%, 20px); background: #101828; color: #fff; padding: 10px 18px; border-radius: 10px; font-size: 13.5px; opacity: 0; pointer-events: none; transition: opacity .2s, transform .2s; z-index: 80; max-width: calc(100vw - 32px); box-shadow: 0 10px 24px rgba(16,24,40,.25); }
  #toast.show { opacity: 1; transform: translate(-50%, 0); }
  #toast.err { background: #b42318; }
  @media (max-width: 560px) {
    .wrap { padding: 18px 12px 36px; }
    .card { padding: 16px; }
    .meta { text-align: left; }
  }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <div class="brand">
        <span class="logo">📶</span>
        <h1>运营商每日签到</h1>
        <span class="ver" id="ver"></span>
      </div>
      <p class="sub">浏览器里填手机号 → 收短信验证码 → 登录一次，登录态自动保活，每天定时签到并推送结果。</p>
    </div>
    <div class="meta" id="meta"></div>
  </header>

  <div class="toolbar">
    <button class="btn" id="btn-run">立即执行一轮</button>
    <button class="btn ghost" id="btn-refresh">校验登录态</button>
    <span class="action-msg" id="action-msg"></span>
  </div>

  <main id="providers"></main>

  <section class="card logs">
    <div class="log-head">
      <div class="card-head">
        <span class="name">运行日志</span>
        <span class="pill" id="log-pill">暂无日志</span>
      </div>
      <div class="log-tools">
        <select id="log-day" class="hidden" aria-label="选择日期"></select>
        <button class="btn ghost sm" id="btn-logs" type="button">刷新日志</button>
      </div>
    </div>
    <p class="desc" style="margin:8px 0 0">签到过程、账号结果、推送与保活巡检都记录在这里（北京时间），同一份日志也存到服务器 data/logs/日期.log。</p>
    <pre class="logview" id="logview">加载中…</pre>
  </section>

  <footer>
    登录态与账号仅保存在本服务器 data/ 目录（文件权限 600），不会上传到第三方。<br>
    账号被风控（如登录要求滑块、接口提示操作频繁/限制参与）时会写日志并通过 pushplus 发送「风控告警」；<br>
    确认被风控后可在账号行点「暂停」，暂停期间签到、保活与校验全部跳过，点「恢复」后重新执行。<br>
    若页面没有弹出图形验证码窗口，请确认浏览器能访问腾讯验证码官方域名。
  </footer>
</div>

<!-- 短信登录弹窗 -->
<div class="overlay hidden" id="modal">
  <div class="modal" role="dialog" aria-modal="true" aria-labelledby="modal-title">
    <h2 id="modal-title">短信登录</h2>
    <div class="who" id="modal-who"></div>
    <div class="status" id="modal-status">正在准备…</div>
    <div class="code-row" id="code-row">
      <input id="code-input" type="tel" inputmode="numeric" maxlength="6" autocomplete="one-time-code" placeholder="收到短信后填写 6 位验证码" disabled>
    </div>
    <div class="captcha-box hidden" id="captcha-box">
      <iframe id="captcha-frame" title="中国移动官方安全验证" referrerpolicy="no-referrer"></iframe>
    </div>
    <div class="actions">
      <button class="btn ghost" id="btn-cancel">取消</button>
      <button class="btn ghost hidden" id="btn-resend">重新获取</button>
      <button class="btn hidden" id="btn-login">登录</button>
      <button class="btn hidden" id="btn-send">获取验证码</button>
    </div>
  </div>
</div>

<div id="toast"></div>

<script>
(function () {
  'use strict';

  var PROVIDER_COLORS = { unicom: 'prov-unicom', mobile: 'prov-mobile' };
  var state = null;
  var cards = {};  // provider.key -> 已创建的卡片节点（输入框常驻，不随轮询重建）
  var accessKey = '';
  try { accessKey = localStorage.getItem('carrier_access_key') || ''; } catch (e) {}
  var modal = { provider: null, mobile: '', name: '', title: '', autoSend: false, countdownTimer: null, resendAt: 0, busy: false, codeReady: false, mode: 'web', lastCode: '', challengeId: '' };
  var toastTimer = null;

  function $(sel, root) { return (root || document).querySelector(sel); }

  function toast(msg, isErr) {
    var el = $('#toast');
    el.textContent = msg;
    el.className = 'show' + (isErr ? ' err' : '');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.className = ''; }, 3200);
  }

  function api(path, body) {
    var headers = { 'Content-Type': 'application/json' };
    if (accessKey) headers['X-Access-Key'] = accessKey;
    var opts = { headers: headers, cache: 'no-store' };
    if (body !== undefined) { opts.method = 'POST'; opts.body = JSON.stringify(body); }
    return fetch(path, opts).then(function (res) {
      if (res.status === 401) {
        return askAccess().then(function () { return api(path, body); });
      }
      return res.json().catch(function () { return null; }).then(function (data) {
        if (!res.ok) throw new Error((data && data.message) || ('请求失败 HTTP ' + res.status));
        return data || {};
      });
    });
  }

  function askAccess() {
    var key = window.prompt('该管理台设置了访问口令（WEB_ACCESS_KEY），请输入：');
    if (key === null) return Promise.reject(new Error('未输入访问口令'));
    accessKey = key.trim();
    try { localStorage.setItem('carrier_access_key', accessKey); } catch (e) {}
    return api('/api/state');
  }

  function pad2(n) { return n < 10 ? '0' + n : '' + n; }

  function fmtTime(iso) {
    if (!iso) return '—';
    var d = new Date(iso);
    if (isNaN(d.getTime())) return String(iso).replace('T', ' ').slice(0, 16);
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
  }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  /* ------------------------------------------------------------------ 渲染 */
  function render() {
    if (!state) return;
    $('#ver').textContent = 'v' + (state.version || '');
    var meta = $('#meta');
    meta.textContent = '';
    meta.appendChild(document.createTextNode('每天 ' + (state.run_at_text || '—') + ' 执行'));
    meta.appendChild(document.createElement('br'));
    meta.appendChild(document.createTextNode('下次执行：'));
    meta.appendChild(el('b', '', state.next_run || '—'));
    if (state.push_mode === 'off') {
      meta.appendChild(document.createTextNode(' · 推送已关闭'));
    }

    var root = $('#providers');
    var seen = {};
    (state.providers || []).forEach(function (p) {
      seen[p.key] = true;
      var c = cards[p.key];
      if (!c) {
        c = buildCard(p);
        cards[p.key] = c;
        root.appendChild(c.node);
      }
      updateCard(p, c);
    });
    Object.keys(cards).forEach(function (k) {
      if (!seen[k]) {
        var dead = cards[k];
        if (dead.node.parentNode === root) root.removeChild(dead.node);
        delete cards[k];
      }
    });
  }

  function buildCard(p) {
    var card = el('section', 'card ' + p.key);
    var head = el('div', 'card-head');
    head.appendChild(el('span', 'name', p.name));
    head.appendChild(el('span', 'pill', '短信验证码登录'));
    var count = el('span', 'pill', '登录态 0/0');
    head.appendChild(count);
    card.appendChild(head);
    card.appendChild(el('p', 'desc', p.desc || ''));

    // 添加号码
    var add = el('div', 'addbox');
    var mInput = el('input', 'mobile');
    mInput.type = 'tel'; mInput.inputMode = 'numeric'; mInput.maxLength = 11; mInput.placeholder = '手机号（11 位）'; mInput.autocomplete = 'off';
    var nInput = el('input', 'nick');
    nInput.type = 'text'; nInput.maxLength = 20; nInput.placeholder = '备注（可选）'; nInput.autocomplete = 'off';
    var addBtn = el('button', 'btn sm ' + (PROVIDER_COLORS[p.key] || ''), '获取验证码');
    addBtn.type = 'button';
    function submitAdd() {
      var mobile = (mInput.value || '').replace(/\D/g, '');
      if (!/^1[3-9]\d{9}$/.test(mobile)) { toast('请输入 11 位中国大陆手机号', true); mInput.focus(); return; }
      openModal(p, mobile, (nInput.value || '').trim(), true);
      mInput.value = ''; nInput.value = '';
    }
    addBtn.addEventListener('click', submitAdd);
    mInput.addEventListener('keydown', function (e) { if (e.key === 'Enter') submitAdd(); });
    nInput.addEventListener('keydown', function (e) { if (e.key === 'Enter') submitAdd(); });
    add.appendChild(mInput); add.appendChild(nInput); add.appendChild(addBtn);
    add.appendChild(el('div', 'hint', '获取验证码后请在弹窗里输入短信里的 6 位数字，验证成功即完成登录。'));
    card.appendChild(add);

    // 账号表容器：之后每次刷新只重绘这里，不动上面的输入框
    var host = el('div', 'accounts');
    card.appendChild(host);
    return { node: card, count: count, host: host, sig: null };
  }

  function updateCard(p, c) {
    c.count.textContent = '登录态 ' + p.logged_in + '/' + (p.accounts || []).length +
      (p.paused ? ' · 暂停 ' + p.paused : '');
    var sig = JSON.stringify(p.accounts || []);
    if (sig === c.sig) return;
    c.sig = sig;
    c.host.textContent = '';
    if (!p.accounts || !p.accounts.length) {
      c.host.appendChild(el('div', 'empty', '还没有添加号码。'));
      return;
    }
    c.host.appendChild(buildTable(p));
  }

  function buildTable(p) {
    var wrap = el('div', 'table-wrap');
    var table = document.createElement('table');
    var thead = document.createElement('thead');
    var htr = document.createElement('tr');
    ['手机号', '备注', '登录态', '更新时间', '操作'].forEach(function (t, i) {
      var th = el('th', '', t);
      if (i === 4) th.style.textAlign = 'right';
      htr.appendChild(th);
    });
    thead.appendChild(htr); table.appendChild(thead);
    var tbody = document.createElement('tbody');
    p.accounts.forEach(function (a) {
      var tr = document.createElement('tr');
      var tdM = el('td', 'mono', a.mobile_masked || a.mobile);
      if (a.source === 'env') tdM.appendChild(el('span', 'tag-env', 'env'));
      if (a.risk && a.risk.time) {
        var riskTag = el('span', 'tag-risk', '风控');
        riskTag.title = '最近风控告警：' + a.risk.time + ' ' + (a.risk.message || a.risk.code || '');
        tdM.appendChild(riskTag);
      }
      tr.appendChild(tdM);
      tr.appendChild(el('td', 'nick', a.name || '—'));
      var tdS = document.createElement('td');
      var b = el('span', 'badge ' + (a.logged_in ? 'ok' : 'no'));
      b.appendChild(el('span', 'dot'));
      b.appendChild(document.createTextNode(a.logged_in ? '已登录' : '需登录'));
      tdS.appendChild(b);
      if (a.paused) {
        var pb = el('span', 'badge paused', '已暂停');
        pb.title = '已暂停：签到、保活与校验都会跳过，点「恢复」后重新执行';
        tdS.appendChild(pb);
      }
      if (a.app_logged_in) {
        var appTag = el('span', 'tag-app', 'APP');
        appTag.title = 'App 身份已保存（App 版签到 / 更多活动）';
        tdS.appendChild(appTag);
      }
      tr.appendChild(tdS);
      tr.appendChild(el('td', 'time', a.logged_in ? fmtTime(a.updated_at) : '—'));
      var tdO = el('td', 'ops');
      var runBtn = el('button', 'btn sm', '执行');
      runBtn.type = 'button';
      runBtn.title = a.paused ? '该账号已暂停，恢复后才能执行'
        : ((a.logged_in || a.app_logged_in) ? '只执行这个账号的签到任务' : '请先完成短信登录');
      if (a.paused || (!a.logged_in && !a.app_logged_in)) runBtn.disabled = true;
      runBtn.addEventListener('click', function () { runAccount(p, a, runBtn); });
      tdO.appendChild(runBtn);
      var loginBtn = el('button', 'btn sm ghost', a.logged_in ? '重新登录' : '去登录');
      loginBtn.type = 'button';
      loginBtn.addEventListener('click', function () { openModal(p, a.mobile, a.name || '', false, 'web'); });
      tdO.appendChild(loginBtn);
      if (p.key === 'mobile') {
        var appBtn = el('button', 'btn sm ghost', a.app_logged_in ? 'App 重登' : 'App 登录');
        appBtn.type = 'button';
        appBtn.title = '用中国移动 App 身份短信登录：解锁 App 版签到（本月签到日历 / App 奖品池）与后续更多活动';
        appBtn.addEventListener('click', function () { openModal(p, a.mobile, a.name || '', false, 'app'); });
        tdO.appendChild(appBtn);
      }
      var pauseBtn = el('button', 'btn sm ghost', a.paused ? '恢复' : '暂停');
      pauseBtn.type = 'button';
      pauseBtn.title = a.paused ? '恢复该账号：下次执行与保活重新包含它' : '暂停该账号：跳过签到、保活与校验（被风控时用）';
      pauseBtn.addEventListener('click', function () { togglePause(p, a, pauseBtn); });
      tdO.appendChild(pauseBtn);
      if (a.source !== 'env') {
        var delBtn = el('button', 'btn sm danger', '删除');
        delBtn.type = 'button';
        delBtn.addEventListener('click', function () { removeAccount(p, a); });
        tdO.appendChild(delBtn);
      }
      tr.appendChild(tdO);
      tbody.appendChild(tr);
    });
    table.appendChild(tbody); wrap.appendChild(table);
    return wrap;
  }

  function loadState() {
    return api('/api/state').then(function (data) {
      state = data;
      render();
    });
  }

  function runAccount(p, a, btn) {
    if (btn) btn.disabled = true;
    api('/api/run', { provider: p.key, mobile: a.mobile }).then(function (r) {
      if (r.message) $('#action-msg').textContent = r.message;
      toast(r.message || '已触发执行');
      setTimeout(function () {
        if (btn) btn.disabled = false;
        loadLogs(false).catch(function () {});
        loadState().catch(function () {});
      }, 2500);
    }).catch(function (e) {
      if (btn) btn.disabled = false;
      toast(e.message || '触发失败', true);
    });
  }

  function removeAccount(p, a) {
    var label = a.mobile_masked || a.mobile;
    if (!window.confirm('确定删除 ' + p.name + ' ' + label + ' 吗？\n将同时清除该号码的登录态。')) return;
    api('/api/remove', { provider: p.key, mobile: a.mobile }).then(function (r) {
      toast(r.message || '已删除');
      return loadState();
    }).catch(function (e) { toast(e.message || '删除失败', true); });
  }

  function togglePause(p, a, btn) {
    var to = a.paused ? 'resume' : 'pause';
    if (btn) btn.disabled = true;
    api('/api/' + to, { provider: p.key, mobile: a.mobile }).then(function (r) {
      toast(r.message || (to === 'pause' ? '已暂停' : '已恢复'));
      return loadState();
    }).catch(function (e) {
      if (btn) btn.disabled = false;
      toast(e.message || '操作失败', true);
    });
  }

  /* ------------------------------------------------------------------ 弹窗 */
  function setStatus(text, cls) {
    var s = $('#modal-status');
    s.textContent = text;
    s.className = 'status' + (cls ? ' ' + cls : '');
  }

  function clearCountdown() {
    if (modal.countdownTimer) { clearInterval(modal.countdownTimer); modal.countdownTimer = null; }
  }

  function startCountdown(seconds) {
    clearCountdown();
    var resend = $('#btn-resend');
    modal.resendAt = Date.now() + seconds * 1000;
    function tick() {
      var left = Math.max(0, Math.ceil((modal.resendAt - Date.now()) / 1000));
      if (left > 0) {
        resend.disabled = true;
        resend.textContent = '重新获取 (' + left + 's)';
      } else {
        resend.disabled = false;
        resend.textContent = '重新获取';
        clearCountdown();
      }
    }
    tick();
    modal.countdownTimer = setInterval(tick, 250);
  }

  function openModal(p, mobile, name, autoSend, mode) {
    modal.provider = p.key; modal.mobile = mobile; modal.name = name || ''; modal.busy = false;
    modal.codeReady = false; modal.resendAt = 0;
    modal.mode = (mode === 'app' && p.key === 'mobile') ? 'app' : 'web';
    modal.lastCode = ''; modal.challengeId = '';
    hideSlider();
    $('#modal-title').textContent = p.name + (modal.mode === 'app' ? ' · App 登录' : ' · 短信登录');
    var who = $('#modal-who');
    who.textContent = '';
    who.appendChild(document.createTextNode('手机号 '));
    who.appendChild(el('b', '', mobile.replace(/^(\d{3})\d{4}(\d{4})$/, '$1****$2')));
    if (name) who.appendChild(document.createTextNode('（' + name + '）'));
    var inp = $('#code-input');
    inp.value = '';
    inp.disabled = true;
    $('#code-row').classList.remove('hidden');
    $('#btn-login').classList.remove('hidden');
    $('#btn-login').disabled = true;
    $('#btn-resend').classList.add('hidden');
    $('#btn-send').classList.remove('hidden');
    $('#btn-send').disabled = false;
    $('#btn-send').textContent = '获取验证码';
    $('#btn-send').className = 'btn ' + (PROVIDER_COLORS[p.key] || '');
    clearCountdown();
    setStatus(modal.mode === 'app'
      ? '中国移动 App 身份登录：点「获取验证码」，短信里的 6 位数字填在下方输入框，再点「登录」。若官方要求滑块验证，会在下方弹出官方滑块，手动拖一下即可继续。'
      : '点「获取验证码」，短信里的 6 位数字填在下方输入框，再点「登录」。');
    $('#modal').classList.remove('hidden');
    if (autoSend) doSend('');
  }

  function closeModal() {
    clearCountdown();
    hideSlider();
    modal.provider = null; modal.mobile = ''; modal.busy = false; modal.codeReady = false;
    modal.mode = 'web'; modal.lastCode = ''; modal.challengeId = '';
    $('#code-input').disabled = true;
    $('#btn-login').disabled = true;
    $('#modal').classList.add('hidden');
  }

  function busy(flag) {
    modal.busy = flag;
    $('#code-input').disabled = flag || !modal.codeReady;
    ['btn-send', 'btn-login', 'btn-resend', 'btn-cancel'].forEach(function (id) {
      var b = document.getElementById(id);
      if (!b) return;
      if (id === 'btn-resend' && Date.now() < modal.resendAt) { b.disabled = true; return; }
      if (id === 'btn-login' && !modal.codeReady) { b.disabled = true; return; }
      b.disabled = flag;
    });
  }

  function doSend(resultToken) {
    if (modal.busy || !modal.provider) return;
    busy(true);
    setStatus(modal.mode === 'app' ? '正在请求发送 App 登录验证码…' : '正在请求发送短信验证码…');
    var path = modal.mode === 'app' ? '/api/app_send' : '/api/send';
    api(path, { provider: modal.provider, mobile: modal.mobile, name: modal.name, result_token: resultToken || '' })
      .then(function (r) {
        busy(false);
        if (!r.ok) {
          setStatus(r.message || '发送失败', 'err');
          if (r.retry_after) startCountdown(r.retry_after);
          return;
        }
        if (r.status === 'captcha_required') {
          startCaptcha(r.challenge_mobile || '');
          return;
        }
        onSent(r);
      })
      .catch(function (e) { busy(false); setStatus(e.message || '发送失败，请重试', 'err'); });
  }

  function onSent(r) {
    modal.codeReady = true;
    var inp = $('#code-input');
    inp.disabled = false;
    $('#btn-login').disabled = false;
    setStatus(r.message || '验证码已发送：把短信里的 6 位数字填在下方输入框，再点「登录」', 'ok');
    $('#btn-send').classList.add('hidden');
    $('#btn-resend').classList.remove('hidden');
    startCountdown(Number(r.retry_after) || 60);
    setTimeout(function () { try { inp.focus(); } catch (e) {} }, 30);
  }

  function startCaptcha(challengeMobile) {
    if (typeof window.TencentCaptcha === 'undefined') {
      setStatus('无法加载腾讯图形验证码（浏览器需能访问外网）。请稍后点「获取验证码」重试，或用手机流量打开本页面。', 'err');
      $('#btn-send').disabled = false;
      return;
    }
    setStatus('联通要求图形验证码校验，请在弹出的窗口中完成验证…');
    var cap = new window.TencentCaptcha('195809716', function (res) {
      if (!res || res.ret !== 0 || !res.ticket) {
        setStatus('已取消图形验证码校验。可点「获取验证码」重新尝试。', 'err');
        $('#btn-send').disabled = false;
        return;
      }
      setStatus('图形验证码校验通过，正在发送短信…');
      api('/api/captcha', {
        provider: modal.provider, mobile: modal.mobile,
        challenge_mobile: challengeMobile, ticket: res.ticket, randstr: res.randstr
      }).then(function (c) {
        if (!c.ok) { setStatus(c.message || '图形验证码校验失败，请重试', 'err'); $('#btn-send').disabled = false; return; }
        doSend(c.result_token || '');
      }).catch(function (e) { setStatus(e.message || '图形验证码校验失败', 'err'); $('#btn-send').disabled = false; });
    });
    cap.show();
  }

  function hideSlider() {
    var box = $('#captcha-box');
    if (!box) return;
    box.classList.add('hidden');
    var frame = $('#captcha-frame');
    if (frame) frame.src = 'about:blank';
    modal.challengeId = '';
  }

  function showSlider(challenge, message) {
    if (!challenge || !challenge.id || !challenge.app_id) {
      setStatus(message || '官方要求完成滑块验证，但未返回验证参数，请重新获取验证码再试', 'err');
      return;
    }
    modal.challengeId = challenge.id;
    var frame = $('#captcha-frame');
    // 同时把 app_id 传给承载页，滑块组件用同一个官方 appId 初始化
    frame.src = '/login-captcha.html?challenge_id=' + encodeURIComponent(challenge.id) +
      '&app_id=' + encodeURIComponent(challenge.app_id) + '&t=' + Date.now();
    $('#captcha-box').classList.remove('hidden');
    setStatus(message || '官方要求滑块验证：请在下方拖动官方滑块，通过后会自动继续本次登录。');
  }

  function submitLogin(riskToken, challengeId) {
    if (modal.busy || !modal.provider) return;
    var code = modal.lastCode || ($('#code-input').value || '').replace(/\D/g, '');
    if (!/^\d{6}$/.test(code)) return;
    busy(true);
    setStatus(riskToken ? '滑块验证通过，正在提交并保存登录态…' : '正在登录并保存登录态…');
    var body = { provider: modal.provider, mobile: modal.mobile, code: code };
    if (riskToken) { body.risk_token = riskToken; body.challenge_id = challengeId || ''; }
    api(modal.mode === 'app' ? '/api/app_login' : '/api/login', body)
      .then(function (r) {
        busy(false);
        if (!r.ok) {
          if (modal.mode === 'app' && r.code === '214100' && r.challenge) {
            showSlider(r.challenge, r.message);
            return;
          }
          setStatus(r.message || '登录失败', 'err');
          return;
        }
        hideSlider();
        setStatus(r.message || '登录成功', 'ok');
        toast(r.message || '登录成功');
        closeModal();
        loadState().catch(function () {});
      })
      .catch(function (e) { busy(false); setStatus(e.message || '登录失败，请重试', 'err'); });
  }

  function doLogin() {
    if (modal.busy || !modal.provider) return;
    if (!modal.codeReady) { setStatus('还没有发送验证码：请先点「获取验证码」，收到短信后再把 6 位数字填进来', 'err'); return; }
    var code = ($('#code-input').value || '').replace(/\D/g, '');
    if (!/^\d{6}$/.test(code)) { setStatus('请输入短信里的 6 位数字验证码', 'err'); $('#code-input').focus(); return; }
    modal.lastCode = code;
    modal.challengeId = '';
    hideSlider();
    submitLogin('', '');
  }

  window.addEventListener('message', function (e) {
    if (e.origin !== location.origin || !e.data || e.data.type !== 'app-login-captcha-success') return;
    if (!modal.provider || modal.mode !== 'app' || !modal.challengeId) return;
    if (e.data.challenge_id !== modal.challengeId) return;
    var token = String(e.data.token || '');
    if (!token) return;
    var challenge = modal.challengeId;
    modal.challengeId = '';
    submitLogin(token, challenge);
  });

  /* ------------------------------------------------------------------ 日志 */
  var logsState = { day: '', sig: '', inited: false };

  function loadLogs(showErr) {
    var path = '/api/logs?limit=400' + (logsState.day ? '&day=' + encodeURIComponent(logsState.day) : '');
    return api(path).then(function (d) {
      if (!d || !d.ok) return;
      var days = d.days || [];
      var sel = $('#log-day');
      var wanted = days.join(',');
      if (sel.getAttribute('data-days') !== wanted) {
        sel.setAttribute('data-days', wanted);
        sel.textContent = '';
        days.forEach(function (day) {
          var opt = document.createElement('option');
          opt.value = day;
          opt.textContent = day;
          sel.appendChild(opt);
        });
        sel.classList.toggle('hidden', !days.length);
      }
      if (d.day) sel.value = d.day;
      logsState.day = d.day || '';
      $('#log-pill').textContent = d.day ? (d.day + ' · 共 ' + (d.total || 0) + ' 行') : '暂无日志';
      var view = $('#logview');
      var text = (d.lines || []).join('\n');
      var sig = (d.day || '-') + '|' + text;
      if (sig === logsState.sig) return;
      // 用户正在选中文字复制时先不替换，避免选区被打断
      var hasSelection = false;
      try { hasSelection = !!(window.getSelection && String(window.getSelection())); } catch (e) {}
      if (hasSelection && logsState.inited) {
        if (showErr) toast('请先取消文字选中，再刷新日志', true);
        return;
      }
      var atBottom = view.scrollHeight - view.scrollTop - view.clientHeight < 48;
      var firstShow = !logsState.inited;
      logsState.sig = sig;
      logsState.inited = true;
      view.textContent = text || '暂无日志：尚未执行过任务。点上方「立即执行一轮」后会显示签到过程与结果。';
      if (atBottom || firstShow) view.scrollTop = view.scrollHeight;
    }).catch(function (e) {
      if (showErr) toast(e.message || '读取日志失败', true);
      throw e;
    });
  }

  $('#btn-logs').addEventListener('click', function () {
    loadLogs(false).then(function () { toast('日志已刷新'); }).catch(function (e) { toast(e.message || '读取日志失败', true); });
  });
  $('#log-day').addEventListener('change', function () {
    logsState.day = this.value;
    loadLogs(true).catch(function () {});
  });

  /* ------------------------------------------------------------------ 事件绑定 */
  $('#btn-cancel').addEventListener('click', closeModal);
  $('#btn-send').addEventListener('click', function () { doSend(''); });
  $('#btn-resend').addEventListener('click', function () { doSend(''); });
  $('#btn-login').addEventListener('click', doLogin);
  $('#code-input').addEventListener('keydown', function (e) { if (e.key === 'Enter') doLogin(); });
  $('#code-input').addEventListener('input', function () {
    this.value = (this.value || '').replace(/\D/g, '').slice(0, 6);
  });
  $('#modal').addEventListener('click', function (e) { if (e.target === this) closeModal(); });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') closeModal(); });

  $('#btn-run').addEventListener('click', function () {
    var btn = this;
    btn.disabled = true;
    api('/api/run', {}).then(function (r) {
      $('#action-msg').textContent = r.message || '已触发执行';
      toast(r.message || '已触发执行');
      setTimeout(function () { btn.disabled = false; }, 3000);
      // 执行在后台进行，稍后自动刷新日志与账号状态
      setTimeout(function () { loadLogs(false).catch(function () {}); loadState().catch(function () {}); }, 2500);
    }).catch(function (e) { btn.disabled = false; toast(e.message || '触发失败', true); });
  });

  $('#btn-refresh').addEventListener('click', function () {
    var btn = this, msg = $('#action-msg');
    btn.disabled = true;
    msg.textContent = '正在校验登录态…';
    api('/api/refresh', {}).then(function (r) {
      btn.disabled = false;
      msg.textContent = (r.lines || []).join('\n') || '完成';
      toast('登录态校验完成');
      loadState().catch(function () {});
    }).catch(function (e) { btn.disabled = false; msg.textContent = ''; toast(e.message || '校验失败', true); });
  });

  loadState().then(function () { return loadLogs(false); }).catch(function (e) { toast(e.message || '加载失败', true); });
  setInterval(function () {
    if (document.hidden || modal.provider) return;
    loadState().catch(function () {});
    loadLogs(false).catch(function () {});
  }, 20000);
})();
</script>
</body>
</html>
"""

# 登录弹窗内嵌的官方滑块承载页：加载 /login-verification 代理下的官方组件，成功后 postMessage 给父页面
LOGIN_CAPTCHA_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>中国移动登录安全验证</title>
<style>
  html, body { margin: 0; padding: 0; background: #fff; }
  body { font: 13px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif; color: #475467; text-align: center; padding: 10px 8px; }
  #verify { min-height: 40px; }
  #status { margin: 8px 0 0; white-space: pre-wrap; }
  #retry { margin-top: 8px; padding: 6px 12px; font: inherit; border: 1px solid #d0d5dd; border-radius: 8px; background: #fff; color: #101828; cursor: pointer; }
</style>
</head>
<body>
<div id="verify"></div>
<p id="status" role="status">正在加载官方验证…</p>
<button id="retry" type="button" hidden>重新加载验证</button>
<script>
(function () {
  'use strict';
  var root = location.origin + '/login-verification/mgt/';
  var params = new URLSearchParams(location.search);
  var challengeId = params.get('challenge_id') || '';
  var appId = params.get('app_id') || '';
  var statusEl = document.getElementById('status');
  var verify = document.getElementById('verify');
  var retry = document.getElementById('retry');
  var finished = false;
  var failed = false;

  function fail(message) {
    if (finished || failed) return;
    failed = true;
    verify.replaceChildren();
    statusEl.textContent = message || '官方验证加载失败，请点击「重新加载验证」。';
    retry.hidden = false;
  }
  retry.addEventListener('click', function () { location.reload(); });
  if (!challengeId || !appId) { fail('登录验证已失效，请回到登录弹窗重新获取验证码。'); retry.hidden = true; return; }

  var script = document.createElement('script');
  script.src = root + 'decision-captcha/zw-captcha/index.js';
  script.onerror = function () { fail(); };
  script.onload = function () {
    if (failed || finished) return;
    statusEl.textContent = '请手动拖动官方滑块，通过后会自动继续本次登录。';
    if (!window._zw || !window._zw.Captcha) { fail(); return; }
    window._zw.Captcha(verify, {
      appId: appId,
      language: 'cn',
      isSaaS: false,
      showVoice: false,
      apiServer: root + 'decision-captcha',
      constIDServer: root + 'decision-engine/udid/m1',
      constID_js: root + 'decision-captcha/zw-captcha/libs/const-id.js',
      ua_js: root + 'decision-captcha/zw-captcha/libs/greenseer.js',
      path: root + 'decision-captcha/zw-captcha/',
      style: 'embed',
      width: Math.min(300, document.documentElement.clientWidth - 16),
      success: function (token) {
        if (finished || failed) return;
        if (typeof token !== 'string' || !token || token.length > 4096) { fail('官方未返回有效验证结果，请点击「重新加载验证」。'); return; }
        finished = true;
        statusEl.textContent = '验证通过，正在核对登录结果…';
        parent.postMessage({ type: 'app-login-captcha-success', challenge_id: challengeId, token: token }, location.origin);
      },
      fail: function () { fail('验证未通过，请点击「重新加载验证」后再试。'); },
      failSafe: function () { fail(); }
    }).on('loadFail', function () { fail(); });
  };
  document.head.appendChild(script);
})();
</script>
</body>
</html>
"""
