/* LocalForge Mobile 0.1.0-alpha — shared web UI (Android WebView + iOS WKWebView + browser).
 * Guest / offline-first: no account, no external assets, settings and chats live on-device.
 */
(function () {
  'use strict';

  var VERSION = '0.1.0-alpha';
  var LS_CHAT = 'lf.chat.v1';
  var LS_STANDALONE = 'lf.standalone.v1';

  function $(id) { return document.getElementById(id); }
  function h(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function fmtBytes(n) {
    n = Number(n) || 0;
    if (n >= 1073741824) return (n / 1073741824).toFixed(2) + ' GB';
    if (n >= 1048576) return (n / 1048576).toFixed(1) + ' MB';
    if (n >= 1024) return (n / 1024).toFixed(0) + ' KB';
    return n + ' B';
  }
  function fmtDur(ms) {
    var s = Math.max(0, Math.floor(ms / 1000));
    var m = Math.floor(s / 60), hh = Math.floor(m / 60);
    if (hh > 0) return hh + 'h ' + (m % 60) + 'm';
    if (m > 0) return m + 'm ' + (s % 60) + 's';
    return s + 's';
  }
  function clampInt(v, lo, hi, fallback) {
    var n = parseInt(v, 10);
    if (isNaN(n)) n = fallback;
    return Math.max(lo, Math.min(hi, n));
  }
  function clampNum(v, lo, hi, fallback) {
    var n = parseFloat(v);
    if (isNaN(n)) n = fallback;
    return Math.max(lo, Math.min(hi, n));
  }
  function hostOf(url) {
    var u = (url || '').trim();
    if (!u) return 'not configured';
    try { return new URL(u).host; } catch (e) {
      return u.replace(/^https?:\/\//i, '').split('/')[0] || 'server';
    }
  }
  function stripSlash(u) { return (u || '').trim().replace(/\/+$/, ''); }

  // ------------------------------------------------------------------ state

  var S = {
    native: false,
    platform: 'web',
    view: 'chat',
    info: null,
    settings: { mode: 'local', remoteUrl: '', apiKey: '', activeModel: '', threads: 4, ctx: 4096, autoStart: true },
    formMode: 'local',
    standalone: { remoteUrl: '', apiKey: '', model: '', temp: 0.7 },
    nativeModels: [],
    activeModel: '',
    remoteModels: [],
    remoteError: '',
    remoteLoading: false,
    remoteTriedFor: null,
    chat: [],
    streaming: false,
    stopRequested: false,
    abort: null,
    live: null,
    stick: true,
    pendingClear: false,
    prevDlState: '',
    dlLocalError: '',
    confirmDelete: null,
    logTimer: 0,
    booted: false
  };

  // ------------------------------------------------------------------ persistence

  function loadLocal() {
    try {
      var raw = localStorage.getItem(LS_CHAT);
      if (raw) {
        var arr = JSON.parse(raw);
        if (Array.isArray(arr)) {
          S.chat = arr.filter(function (m) {
            return m && (m.role === 'user' || m.role === 'assistant') && typeof m.content === 'string';
          }).map(function (m) {
            var o = { role: m.role, content: m.content };
            if (m.reasoning) o.reasoning = String(m.reasoning);
            if (m.stats && typeof m.stats === 'object') o.stats = m.stats;
            if (m.stopped) o.stopped = true;
            if (m.error) o.error = String(m.error);
            return o;
          });
        }
      }
    } catch (e) { S.chat = []; }
    try {
      var st = JSON.parse(localStorage.getItem(LS_STANDALONE) || 'null');
      if (st && typeof st === 'object') {
        S.standalone.remoteUrl = stripSlash(st.remoteUrl || '');
        S.standalone.apiKey = typeof st.apiKey === 'string' ? st.apiKey : '';
        S.standalone.model = typeof st.model === 'string' ? st.model : '';
        S.standalone.temp = clampNum(st.temp, 0, 2, 0.7);
      }
    } catch (e) { /* defaults */ }
  }

  function saveStandalone() {
    try { localStorage.setItem(LS_STANDALONE, JSON.stringify(S.standalone)); } catch (e) { /* ignore */ }
  }

  function saveChat() {
    try {
      var out = S.chat.filter(function (m) { return !m.streaming && !m.transient; }).slice(-120).map(function (m) {
        var o = { role: m.role, content: m.content || '' };
        if (m.reasoning) o.reasoning = m.reasoning;
        if (m.stats) o.stats = m.stats;
        if (m.stopped) o.stopped = true;
        if (m.error) o.error = m.error;
        return o;
      });
      localStorage.setItem(LS_CHAT, JSON.stringify(out));
    } catch (e) { /* storage full or blocked */ }
  }

  // ------------------------------------------------------------------ host / api

  function normalizeSettings(s) {
    s = s || {};
    return {
      mode: s.mode === 'remote' ? 'remote' : 'local',
      remoteUrl: s.remoteUrl || '',
      apiKey: s.apiKey || '',
      activeModel: s.activeModel || '',
      threads: clampInt(s.threads, 1, 16, 4),
      ctx: clampInt(s.ctx, 512, 32768, 4096),
      autoStart: s.autoStart !== false,
      defaultThreads: s.defaultThreads || 4
    };
  }

  function api(path, body) {
    var opts = { method: body ? 'POST' : 'GET', cache: 'no-store', headers: {} };
    if (body) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    return fetch(path, opts).then(function (r) {
      return r.text().then(function (t) {
        var j = null;
        try { j = t ? JSON.parse(t) : {}; } catch (e) { throw new Error('Unexpected response from native API (HTTP ' + r.status + ')'); }
        if (!r.ok || j.ok === false) throw new Error((j && j.error) || ('HTTP ' + r.status));
        return j;
      });
    });
  }

  function detectHost() {
    return new Promise(function (resolve) {
      var bridge = window.LocalForgeNative;
      if (bridge && typeof bridge.info === 'function') {
        try {
          var inf = JSON.parse(bridge.info());
          if (inf && inf.native) { resolve({ native: true, platform: inf.platform || 'android' }); return; }
        } catch (e) { /* fall through */ }
      }
      var ua = navigator.userAgent || '';
      var looksApple = /iPhone|iPad|iPod/.test(ua);
      if (location.protocol === 'file:' || location.protocol === 'capacitor:') { resolve({ native: false, platform: looksApple ? 'ios' : 'web' }); return; }
      fetch('/api/ping', { cache: 'no-store' }).then(function (r) {
        if (!r.ok) throw new Error('no');
        return r.json();
      }).then(function (j) {
        if (j && j.ok && j.app === 'LocalForge') resolve({ native: true, platform: j.platform || 'android' });
        else resolve({ native: false, platform: looksApple ? 'ios' : 'web' });
      }).catch(function () {
        resolve({ native: false, platform: looksApple ? 'ios' : 'web' });
      });
    });
  }

  // ------------------------------------------------------------------ toast

  var toastTimer = 0;
  function toast(msg) {
    var t = $('lf-toast');
    if (!t) {
      t = h('div', 'toast');
      t.id = 'lf-toast';
      $('app').appendChild(t);
    }
    t.textContent = msg;
    t.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.classList.remove('show'); }, 2200);
  }

  // ------------------------------------------------------------------ header / status

  function renderHeaderStatus() {
    var pill = $('hdr-status'), txt = $('hdr-status-text');
    var state = 'idle', label = 'IDLE';
    if (S.native && S.info) {
      var st = S.info, sv = st.server || {};
      if (st.backend && st.backend.mode === 'remote') {
        state = 'ready'; label = 'REMOTE · ' + hostOf(st.backend.remoteUrl).toUpperCase();
      } else if (!st.runtime || !st.runtime.available) {
        state = 'error'; label = 'NO ENGINE';
      } else if (sv.running && sv.ready) {
        state = 'ready'; label = 'LOCAL · READY';
      } else if (sv.running) {
        state = 'busy'; label = 'LOCAL · LOADING';
      } else {
        state = 'idle'; label = 'LOCAL · IDLE';
      }
    } else {
      var u = S.standalone.remoteUrl;
      if (u) { state = 'ready'; label = 'REMOTE · ' + hostOf(u).toUpperCase(); }
      else { state = 'idle'; label = 'NOT CONFIGURED'; }
    }
    pill.dataset.state = state;
    txt.textContent = label;
  }

  function chatModelInfo() {
    // returns { text, ready, hint }
    if (S.native && S.info) {
      var st = S.info, sv = st.server || {};
      if (st.backend && st.backend.mode === 'remote') {
        var m = S.settings.activeModel || (S.remoteModels[0] || '');
        return {
          text: 'remote · ' + hostOf(st.backend.remoteUrl) + ' · ' + (m || 'no model'),
          ready: true,
          hint: 'Remote mode. Prompts go to ' + (st.backend.remoteUrl || 'your server') + '.'
        };
      }
      if (!st.runtime || !st.runtime.available) {
        return { text: 'engine unavailable on this device', ready: false, hint: (st.runtime && st.runtime.reason) || 'Switch to Remote in Settings.' };
      }
      if (sv.running && sv.ready) {
        return { text: '● ' + sv.model + ' · ready', ready: true, hint: 'On-device engine ready. Type a message to begin.' };
      }
      if (sv.running) {
        return { text: '◌ ' + sv.model + ' · loading model…', ready: false, hint: 'Loading ' + sv.model + ' into memory — this can take a minute on a phone.' };
      }
      var last = S.settings.activeModel || S.activeModel;
      return {
        text: last ? 'engine stopped · last: ' + last : 'no engine running',
        ready: false,
        hint: 'No engine running yet. Open Models, pick a GGUF and tap RUN — or switch to a remote server in Settings.'
      };
    }
    var u = S.standalone.remoteUrl;
    var model = S.standalone.model || S.remoteModels[0] || '';
    return {
      text: (u ? 'remote · ' + hostOf(u) : 'no server configured') + ' · ' + (model || 'no model'),
      ready: !!u,
      hint: u ? 'Remote mode. Type a message to begin.' : 'Add your server address in Settings to start chatting.'
    };
  }

  function updateChatbar() {
    var info = chatModelInfo();
    $('chat-model').textContent = info.text;
    var hint = $('composer-hint');
    hint.textContent = info.ready
      ? 'guest mode · ' + (S.native && S.info && S.info.backend.mode === 'local' ? 'runs on this device' : 'sends only to your configured server')
      : 'not ready · ' + info.text;
  }

  function renderChatEmptyHint() {
    var hintEl = $('empty-hint');
    if (hintEl) hintEl.textContent = chatModelInfo().hint;
  }

  // ------------------------------------------------------------------ tabs / views

  function switchView(view) {
    if (['chat', 'models', 'server', 'settings'].indexOf(view) < 0) view = 'chat';
    S.view = view;
    var views = document.querySelectorAll('.view');
    for (var i = 0; i < views.length; i++) views[i].classList.toggle('active', views[i].dataset.view === view);
    var tabs = document.querySelectorAll('.tab');
    for (var k = 0; k < tabs.length; k++) tabs[k].classList.toggle('active', tabs[k].dataset.tab === view);

    if (view === 'chat') {
      renderChatEmptyHint();
      scrollToBottom(false);
    } else if (view === 'models') {
      if (S.native) refreshModels();
      maybeAutoFetchRemote();
      renderRemoteModels();
      renderDownload();
    } else if (view === 'server') {
      renderEngine();
      loadLog();
    } else if (view === 'settings') {
      if (S.native) {
        refreshModels().then(function () { if (S.view === 'settings') populateSettingsForm(); });
      }
      populateSettingsForm();
    }
  }

  // ------------------------------------------------------------------ chat

  function scrollToBottom(smooth) {
    var tr = $('transcript');
    if (!tr) return;
    tr.scrollTop = tr.scrollHeight;
  }

  function nearBottom() {
    var tr = $('transcript');
    return tr.scrollHeight - tr.scrollTop - tr.clientHeight < 90;
  }

  function emptyState() {
    var info = chatModelInfo();
    var es = h('div', 'empty-state');
    es.id = 'empty-state';
    var img = document.createElement('img');
    img.src = 'logo.png'; img.alt = ''; img.draggable = false;
    es.appendChild(img);
    es.appendChild(h('div', 'es-name', 'LOCALFORGE'));
    es.appendChild(h('div', 'es-ver', 'v' + VERSION + ' · LOCAL-FIRST'));
    var hint = h('div', 'es-hint', info.hint);
    hint.id = 'empty-hint';
    es.appendChild(hint);
    return es;
  }

  function statsText(m) {
    if (m.streaming) {
      if (S.live && m.content && S.live.t0) {
        return '· ' + ((performance.now() - S.live.t0) / 1000).toFixed(1) + 's · generating…';
      }
      return '';
    }
    if (m.error && !m.content) return '';
    var st = m.stats;
    if (!st) return m.stopped ? '· stopped' : '';
    var parts = [];
    if (typeof st.secs === 'number') parts.push(st.secs.toFixed(1) + 's');
    if (typeof st.tok === 'number') parts.push(st.tok + ' tok');
    if (typeof st.tps === 'number') parts.push(st.tps.toFixed(1) + ' t/s');
    if (m.stopped || st.stopped) parts.push('stopped');
    return parts.length ? '· ' + parts.join(' · ') : '';
  }

  function renderChat() {
    var tr = $('transcript');
    tr.innerHTML = '';
    S.live = null;
    if (!S.chat.length) tr.appendChild(emptyState());
    for (var i = 0; i < S.chat.length; i++) {
      var m = S.chat[i];
      var role = m.role === 'user' ? 'user' : 'assistant';
      var cls = 'msg ' + role + (m.error ? ' error' : '') + (m.streaming ? ' streaming' : '');
      var wrap = h('div', cls);
      wrap.dataset.idx = String(i);
      var roleLabel = role === 'user' ? 'YOU' : ((m.error && !m.content) ? 'SYSTEM' : 'LOCALFORGE');
      wrap.appendChild(h('div', 'msg-role', roleLabel));
      var bubbleCls = 'bubble' + (m.streaming && !m.content ? ' pending' : '');
      var bubble = h('div', bubbleCls);
      var body = h('div', 'msg-body');
      if (m.error) body.textContent = (m.content ? m.content + '\n\n⚠ ' : '⚠ ') + m.error;
      else body.textContent = m.content || '';
      bubble.appendChild(body);
      wrap.appendChild(bubble);
      var stats = h('div', 'msg-stats' + (m.stopped ? ' stopped' : ''), statsText(m));
      wrap.appendChild(stats);
      tr.appendChild(wrap);
      if (m.streaming) {
        S.live = { idx: i, wrap: wrap, bubble: bubble, body: body, stats: stats, t0: performance.now() };
      }
    }
    updateChatbar();
    if (S.view === 'chat') scrollToBottom(false);
  }

  function paintLive() {
    if (!S.live) return;
    var m = S.chat[S.live.idx];
    if (!m) return;
    if (m.error) S.live.body.textContent = (m.content ? m.content + '\n\n⚠ ' : '⚠ ') + m.error;
    else S.live.body.textContent = m.content || '';
    if (m.content) S.live.bubble.classList.remove('pending');
    S.live.stats.textContent = statsText(m);
    if (S.view === 'chat' && S.stick) scrollToBottom(false);
  }

  function setSendState() {
    var btn = $('btn-send'), label = btn.querySelector('.send-label');
    btn.classList.remove('stop', 'stopping');
    btn.disabled = false;
    if (!S.streaming) {
      label.textContent = 'SEND';
      btn.setAttribute('aria-label', 'Send');
    } else if (!S.stopRequested) {
      label.textContent = 'STOP ■';
      btn.classList.add('stop');
      btn.setAttribute('aria-label', 'Stop generating');
    } else {
      label.textContent = 'STOPPING…';
      btn.classList.add('stopping');
      btn.disabled = true;
      btn.setAttribute('aria-label', 'Stopping');
    }
  }

  function firstRemoteModel() {
    return (S.remoteModels && S.remoteModels[0]) || '';
  }

  function resolveModel() {
    if (S.native) {
      if (!S.info) return { error: 'Still connecting to the local service — try again in a moment.' };
      var st = S.info;
      if (S.settings.mode === 'remote') {
        if (!st.backend.remoteUrl) return { error: 'No remote server URL configured. Open Settings → Remote server URL.' };
        var rm = S.settings.activeModel || firstRemoteModel();
        if (!rm) return { error: 'No remote model selected. Open Models → Remote models → FETCH and tap USE, or set Active model in Settings.' };
        return { model: rm };
      }
      if (!st.runtime || !st.runtime.available) return { error: (st.runtime && st.runtime.reason) || 'On-device engine is not available. Switch to Remote in Settings.' };
      var sv = st.server || {};
      if (!sv.running) return { error: 'The on-device engine is not running. Open Models, tap RUN on a model — or Server → START ENGINE.' };
      if (!sv.ready) return { error: 'The model is still loading. Wait until the status shows READY.' };
      return { model: sv.model };
    }
    if (!S.standalone.remoteUrl) return { error: 'No server configured. Open Settings and enter your server URL.' };
    var sm = S.standalone.model || firstRemoteModel();
    if (!sm) return { error: 'No model set. Enter a Model ID in Settings, or open Models → FETCH and tap USE.' };
    return { model: sm };
  }

  function llmUrl(path) {
    if (S.native) return path;
    return stripSlash(S.standalone.remoteUrl) + path;
  }

  function extractError(text, status) {
    var t = (text || '').trim();
    if (t) {
      try {
        var j = JSON.parse(t);
        if (j && j.error) {
          if (typeof j.error === 'string') return j.error;
          if (j.error.message) return String(j.error.message);
        }
        if (j && j.message) return String(j.message);
      } catch (e) { /* plain text */ }
      return t.length > 400 ? t.slice(0, 400) + '…' : t;
    }
    return 'HTTP ' + status;
  }

  function describeNetError(e, where) {
    var msg = (e && e.message) ? e.message : String(e);
    if (/failed to fetch|networkerror|load failed|network request failed/i.test(msg)) {
      return 'Could not reach ' + (where || 'the server') + '. Check the URL, that the server is running, and that it allows browser origins (--cors-origins "*").';
    }
    return msg;
  }

  function chatError(text) {
    S.chat.push({ role: 'assistant', content: '', error: text, transient: true });
    saveChat();
    renderChat();
    scrollToBottom(false);
  }

  function payloadMessages() {
    var out = [];
    for (var i = 0; i < S.chat.length; i++) {
      var m = S.chat[i];
      if (m.error || m.transient) continue;
      if (m.role === 'user') out.push({ role: 'user', content: m.content || '' });
      else if (m.role === 'assistant' && !m.streaming && (m.content || '').trim()) out.push({ role: 'assistant', content: m.content });
    }
    return out;
  }

  async function sendMessage() {
    if (S.streaming) return;
    var ta = $('input');
    var text = ta.value.replace(/\s+$/, '');
    if (!text.trim()) return;
    var picked = resolveModel();
    if (picked.error) { chatError(picked.error); return; }

    // history (before adding the new user turn for payload building)
    var history = payloadMessages();
    history.push({ role: 'user', content: text });

    S.chat.push({ role: 'user', content: text });
    ta.value = '';
    autoGrow();
    S.chat.push({ role: 'assistant', content: '', reasoning: '', streaming: true });
    S.streaming = true;
    S.stopRequested = false;
    S.pendingClear = false;
    S.stick = true;
    setSendState();
    renderChat();
    scrollToBottom(false);

    await runCompletion(history, picked.model, S.chat[S.chat.length - 1]);
  }

  async function runCompletion(history, model, msg) {
    var t0 = performance.now();
    var ctrl = new AbortController();
    S.abort = ctrl;
    S.live.t0 = t0;
    var headers = { 'Content-Type': 'application/json' };
    if (!S.native && S.standalone.apiKey) headers['Authorization'] = 'Bearer ' + S.standalone.apiKey;
    var localNative = S.native && S.settings.mode !== 'remote';
    var payload = {
      model: model,
      messages: history,
      stream: true,
      temperature: S.native ? 0.7 : S.standalone.temp
    };
    if (localNative) {
      // Mobile has no THINK route: ask the on-device llama-server for a
      // direct answer and keep a real answer window so generation cannot
      // end inside a hidden reasoning pass with no reply.
      payload.max_tokens = 1024;
      payload.chat_template_kwargs = { enable_thinking: false };
    }
    var usage = null;
    try {
      var res = await fetch(llmUrl('/v1/chat/completions'), {
        method: 'POST', headers: headers, cache: 'no-store', signal: ctrl.signal, body: JSON.stringify(payload)
      });
      if (!res.ok) {
        var errBody = '';
        try { errBody = await res.text(); } catch (e) { /* ignore */ }
        throw new Error(extractError(errBody, res.status));
      }
      var ct = (res.headers.get('content-type') || '').toLowerCase();
      if (ct.indexOf('text/event-stream') < 0 || !res.body || !res.body.getReader) {
        // Some servers / proxies reply with a plain JSON completion.
        var raw = await res.text();
        var j = null;
        try { j = JSON.parse(raw); } catch (e) { throw new Error('Unexpected response from server: ' + raw.slice(0, 240)); }
        if (j && j.error) throw new Error((j.error && j.error.message) || String(j.error));
        var ch = j && j.choices && j.choices[0] && j.choices[0].message;
        if (!ch) throw new Error('Server response had no message content.');
        // Mobile is direct-answer only: never surface a hidden thinking trace.
        msg.content = ch.content || '';
        if (!msg.content.trim()) msg.content = '(empty response)';
        usage = j.usage || null;
        paintLive();
      } else {
        var reader = res.body.getReader();
        var dec = new TextDecoder('utf-8');
        var buf = '';
        var finished = false;
        while (!finished) {
          var r = await reader.read();
          if (r.done) break;
          buf += dec.decode(r.value, { stream: true });
          var nl;
          while ((nl = buf.indexOf('\n')) >= 0) {
            var line = buf.slice(0, nl).replace(/\r$/, '');
            buf = buf.slice(nl + 1);
            if (!line || line.charAt(0) === ':') continue;
            if (line.indexOf('data:') !== 0) continue;
            var data = line.slice(5).trim();
            if (data === '[DONE]') { finished = true; break; }
            var ev = null;
            try { ev = JSON.parse(data); } catch (e) { continue; }
            if (ev && ev.error) throw new Error((ev.error && ev.error.message) || String(ev.error));
            if (ev && ev.usage) usage = ev.usage;
            var d = ev && ev.choices && ev.choices[0] && (ev.choices[0].delta || ev.choices[0].message);
            if (!d) continue;
            var changed = false;
            // Ignore reasoning_content: mobile stays on the direct path.
            if (typeof d.content === 'string' && d.content) {
              msg.content = (msg.content || '') + d.content;
              changed = true;
            }
            if (changed) paintLive();
          }
        }
        try { reader.cancel(); } catch (e) { /* ignore */ }
      }
      if (!(msg.content || '').trim()) msg.content = '(empty response)';
      var secs = Math.max(0.001, (performance.now() - t0) / 1000);
      var completion = usage && typeof usage.completion_tokens === 'number' ? usage.completion_tokens : null;
      msg.stats = {
        secs: secs,
        tok: completion,
        tps: (completion != null && secs > 0) ? completion / secs : null,
        stopped: false
      };
      msg.stopped = false;
      finishStream(false);
    } catch (e) {
      if (ctrl.signal.aborted || S.stopRequested || (e && e.name === 'AbortError')) {
        var secs2 = Math.max(0.001, (performance.now() - t0) / 1000);
        msg.stats = { secs: secs2, tok: null, tps: null, stopped: true };
        msg.stopped = true;
        if (!(msg.content || '').trim()) msg.content = '(stopped)';
        finishStream(true);
      } else {
        msg.error = describeNetError(e, S.native ? 'the server' : 'the server at ' + hostOf(S.standalone.remoteUrl));
        finishStream(false);
      }
    }
  }

  function finishStream(stopped) {
    var m = S.chat[S.chat.length - 1];
    if (m && m.role === 'assistant') {
      m.streaming = false;
      if (stopped) m.stopped = true;
    }
    S.streaming = false;
    S.stopRequested = false;
    S.abort = null;
    S.live = null;
    if (S.pendingClear) {
      S.pendingClear = false;
      S.chat = [];
    }
    setSendState();
    saveChat();
    renderChat();
    scrollToBottom(false);
  }

  function requestStop() {
    if (!S.streaming || S.stopRequested) return;
    S.stopRequested = true;
    setSendState();
    try { if (S.abort) S.abort.abort(); } catch (e) { /* ignore */ }
  }

  function clearChat() {
    if (S.streaming) { S.pendingClear = true; requestStop(); return; }
    S.chat = [];
    saveChat();
    renderChat();
    toast('Chat cleared');
  }

  function autoGrow() {
    var ta = $('input');
    ta.style.height = 'auto';
    ta.style.height = Math.min(ta.scrollHeight, 132) + 'px';
  }

  // ------------------------------------------------------------------ native state polling

  function pollState() {
    if (!S.native) return Promise.resolve();
    return fetch('/api/state', { cache: 'no-store' }).then(function (r) { return r.json(); }).then(function (st) {
      if (!st || !st.ok) return;
      S.info = st;
      S.settings = normalizeSettings(st.settings);
      var sv = st.server || {};
      if (sv.model) S.activeModel = sv.model;
      else if (S.settings.activeModel) S.activeModel = S.settings.activeModel;
      onState(st);
    }).catch(function () { /* service restarting */ });
  }

  function onState(st) {
    var sv = st.server || {};
    var dl = st.download || null;
    var dlState = dl ? dl.state + ':' + dl.name : '';

    renderHeaderStatus();
    updateChatbar();
    renderChatEmptyHint();
    renderEngine();
    renderDownload();

    // refresh model list when anything it displays changed
    var sig = [sv.running ? 1 : 0, sv.ready ? 1 : 0, sv.loading ? 1 : 0, sv.model || '', S.settings.activeModel || '',
      st.models ? st.models.count : 0, dl ? dlState : ''].join('|');
    if (S.lastSig !== sig) {
      S.lastSig = sig;
      refreshModels();
    }
    if (S.view === 'server' && (sv.running || sv.loading)) loadLog();

    // transitioning into a download clears old local errors
    if (dl && dl.state === 'downloading' && S.prevDlState !== 'downloading') S.dlLocalError = '';
    S.prevDlState = dl ? dl.state : '';
  }

  function refreshModels() {
    if (!S.native) return Promise.resolve();
    return api('/api/models').then(function (j) {
      S.nativeModels = j.models || [];
      S.activeModel = j.active || S.activeModel;
      S.importing = j.importing || '';
      S.importError = j.importError || '';
      renderModels();
      renderSettingsModelSelect();
    }).catch(function () { /* ignore transient */ });
  }

  function renderModels() {
    var list = $('model-list');
    list.innerHTML = '';
    var models = S.nativeModels;
    var freeMb = S.info && S.info.models ? S.info.models.freeStorageMb : 0;
    $('models-sub').textContent = models.length + (models.length === 1 ? ' model' : ' models') + ' · ' + freeMb + ' MB free';
    $('models-empty').hidden = models.length > 0;

    for (var i = 0; i < models.length; i++) {
      (function (m) {
        var name = m.name;
        var row = h('div', 'mitem' + (m.active ? ' active' : ''));
        row.dataset.name = name;
        var info = h('div', 'mitem-info');
        info.appendChild(h('div', 'mitem-name', name));
        var meta = h('div', 'mitem-meta');
        meta.appendChild(h('span', '', fmtBytes(m.size)));
        if (m.active) meta.appendChild(h('span', 'badge on', 'active'));
        if (m.running && m.ready) meta.appendChild(h('span', 'badge on', 'ready'));
        else if (m.running) meta.appendChild(h('span', 'badge warn', 'loading'));
        info.appendChild(meta);
        row.appendChild(info);

        var actions = h('div', 'mitem-actions');
        if (m.active && m.running) {
          var stop = h('button', 'btn danger small', 'STOP');
          stop.type = 'button';
          stop.addEventListener('click', function () { stopEngine(); });
          actions.appendChild(stop);
          var del = h('button', 'btn ghost small', 'DELETE');
          del.type = 'button'; del.disabled = true; del.title = 'Stop the engine before deleting the active model';
          actions.appendChild(del);
        } else {
          var run = h('button', 'btn primary small', 'RUN');
          run.type = 'button';
          run.addEventListener('click', function () { startEngine(name); });
          actions.appendChild(run);
          var confirming = S.confirmDelete && S.confirmDelete.name === name;
          var del2 = h('button', 'btn small ' + (confirming ? 'danger' : 'ghost'), confirming ? 'SURE?' : 'DELETE');
          del2.type = 'button';
          del2.addEventListener('click', function () { deleteModel(name, confirming); });
          actions.appendChild(del2);
        }
        row.appendChild(actions);
        list.appendChild(row);
      })(models[i]);
    }
    if (S.importing) {
      var imp = h('div', 'empty-note', 'Importing ' + S.importing + '…');
      list.appendChild(imp);
    }
    renderRemoteModels();
  }

  function deleteModel(name, confirming) {
    if (!confirming) {
      S.confirmDelete = { name: name };
      renderModels();
      clearTimeout(deleteModel._timer);
      deleteModel._timer = setTimeout(function () {
        if (S.confirmDelete && S.confirmDelete.name === name) { S.confirmDelete = null; renderModels(); }
      }, 2800);
      return;
    }
    S.confirmDelete = null;
    api('/api/models/delete', { name: name }).then(function () {
      toast('Deleted ' + name);
      return refreshModels().then(pollState);
    }).catch(function (e) {
      toast('Delete failed: ' + e.message);
      renderModels();
    });
  }

  // ------------------------------------------------------------------ remote models

  function remoteSectionVisible() {
    if (!S.native) return true;
    return S.settings.mode === 'remote';
  }

  function maybeAutoFetchRemote() {
    if (!remoteSectionVisible()) return;
    if (!S.native && !S.standalone.remoteUrl) { S.remoteModels = []; S.remoteError = ''; renderRemoteModels(); return; }
    var key = S.native ? 'native-remote' : S.standalone.remoteUrl;
    if (S.remoteLoading || S.remoteTriedFor === key) return;
    fetchRemoteModels();
  }

  function fetchRemoteModels() {
    if (S.remoteLoading) return;
    var key = S.native ? 'native-remote' : S.standalone.remoteUrl;
    if (!S.native && !S.standalone.remoteUrl) {
      S.remoteModels = []; S.remoteError = '';
      renderRemoteModels();
      return;
    }
    S.remoteLoading = true;
    S.remoteTriedFor = key;
    S.remoteError = '';
    renderRemoteModels();
    var ctrl = new AbortController();
    var timer = setTimeout(function () { try { ctrl.abort(); } catch (e) { /* ignore */ } }, 10000);
    var headers = {};
    if (!S.native && S.standalone.apiKey) headers['Authorization'] = 'Bearer ' + S.standalone.apiKey;
    fetch(llmUrl('/v1/models'), { headers: headers, cache: 'no-store', signal: ctrl.signal }).then(function (r) {
      if (!r.ok) return r.text().then(function (t) { throw new Error(extractError(t, r.status)); });
      return r.json();
    }).then(function (j) {
      var arr = (j && (j.data || j.models)) || [];
      S.remoteModels = arr.map(function (m) {
        return typeof m === 'string' ? m : (m.id || m.name || m.model || '');
      }).filter(Boolean);
      S.remoteError = S.remoteModels.length ? '' : 'The server returned an empty model list.';
    }).catch(function (e) {
      S.remoteModels = [];
      S.remoteError = (e && e.name === 'AbortError') ? 'Timed out fetching models.' : describeNetError(e, 'the server');
    }).then(function () {
      clearTimeout(timer);
      S.remoteLoading = false;
      renderRemoteModels();
      renderSettingsModelSelect();
      updateChatbar();
    });
  }

  function renderRemoteModels() {
    var sec = $('sec-remote');
    if (!sec) return;
    sec.hidden = !remoteSectionVisible();
    if (sec.hidden) return;
    var list = $('remote-list');
    list.innerHTML = '';
    var empty = $('remote-empty');
    var active = S.native ? (S.settings.activeModel || '') : (S.standalone.model || '');
    if (!S.native && !S.standalone.remoteUrl) {
      empty.hidden = false;
      empty.textContent = 'No remote endpoint configured. Add a server URL in Settings, then tap FETCH.';
      return;
    }
    if (S.remoteError) {
      empty.hidden = false;
      empty.textContent = S.remoteError;
    } else if (S.remoteLoading) {
      empty.hidden = false;
      empty.textContent = 'Fetching models…';
    } else if (!S.remoteModels.length) {
      empty.hidden = false;
      empty.textContent = 'No remote models listed. Tap FETCH, or type a Model ID in Settings.';
    } else {
      empty.hidden = true;
    }
    for (var i = 0; i < S.remoteModels.length; i++) {
      (function (id) {
        var row = h('div', 'mitem' + (id === active ? ' active' : ''));
        var info = h('div', 'mitem-info');
        info.appendChild(h('div', 'mitem-name', id));
        var meta = h('div', 'mitem-meta');
        meta.appendChild(h('span', '', 'remote · ' + hostOf(S.native ? (S.info && S.info.backend.remoteUrl) || '' : S.standalone.remoteUrl)));
        if (id === active) meta.appendChild(h('span', 'badge on', 'active'));
        info.appendChild(meta);
        row.appendChild(info);
        var actions = h('div', 'mitem-actions');
        var use = h('button', 'btn small ' + (id === active ? 'ghost active' : 'primary'), id === active ? 'IN USE' : 'USE');
        use.type = 'button';
        use.addEventListener('click', function () { useRemoteModel(id); });
        actions.appendChild(use);
        row.appendChild(actions);
        list.appendChild(row);
      })(S.remoteModels[i]);
    }
  }

  function useRemoteModel(id) {
    if (S.native) {
      api('/api/settings', { activeModel: id }).then(function (j) {
        S.settings = normalizeSettings(j.settings);
        S.remoteTriedFor = S.remoteTriedFor; // keep list
        toast('Active model: ' + id);
        pollState();
        renderRemoteModels();
        renderSettingsModelSelect();
      }).catch(function (e) { toast('Could not set model: ' + e.message); });
    } else {
      S.standalone.model = id;
      saveStandalone();
      toast('Active model: ' + id);
      renderRemoteModels();
      updateChatbar();
      populateSettingsForm();
    }
  }

  // ------------------------------------------------------------------ download UI

  function renderDownload() {
    if (!S.native) return;
    var dl = S.info ? S.info.download : null;
    var wrap = $('dl-progress'), bar = $('dl-bar'), txt = $('dl-text'), err = $('dl-error');
    var btn = $('btn-dl'), clear = $('btn-dl-clear');
    if (!dl) {
      wrap.hidden = true;
      clear.hidden = true;
      btn.textContent = 'DOWNLOAD';
      btn.className = 'btn primary';
      btn.disabled = false;
      if (!S.dlLocalError) { err.hidden = true; err.textContent = ''; }
      return;
    }
    var downloading = dl.state === 'downloading';
    wrap.hidden = false;
    clear.hidden = downloading;
    btn.textContent = downloading ? 'CANCEL' : 'DOWNLOAD';
    btn.className = downloading ? 'btn danger' : 'btn primary';
    btn.disabled = false;
    var pct = (dl.total > 0) ? Math.min(100, Math.floor(dl.bytes / dl.total * 100)) : -1;
    bar.classList.toggle('indeterminate', downloading && pct < 0);
    if (downloading) bar.style.width = (pct >= 0 ? pct : 35) + '%';
    else bar.style.width = (dl.state === 'done' ? '100%' : '0%');
    if (downloading) {
      txt.textContent = fmtBytes(dl.bytes) + (dl.total > 0 ? ' / ' + fmtBytes(dl.total) + ' · ' + pct + '%' : ' · connecting…');
    } else if (dl.state === 'done') {
      txt.textContent = 'Download complete · ' + dl.name + ' (' + fmtBytes(dl.bytes) + ')';
    } else if (dl.state === 'cancelled') {
      txt.textContent = 'Download cancelled · ' + dl.name;
    } else {
      txt.textContent = 'Download failed' + (dl.error ? ' · ' + dl.error : '') + ' · ' + dl.name;
    }
    if (S.dlLocalError) { err.hidden = false; err.textContent = S.dlLocalError; }
    else { err.hidden = true; err.textContent = ''; }
  }

  function onDownloadClick() {
    if (!S.native) return;
    var dl = S.info ? S.info.download : null;
    if (dl && dl.state === 'downloading') {
      api('/api/models/download/cancel', {}).then(function () { return pollState(); }).catch(function (e) { toast(e.message); });
      return;
    }
    var url = $('dl-url').value.trim();
    var name = $('dl-name').value.trim();
    S.dlLocalError = '';
    if (!/^https?:\/\//i.test(url)) {
      S.dlLocalError = 'Enter an http(s) URL to a .gguf file.';
      renderDownload();
      return;
    }
    api('/api/models/download', { url: url, name: name }).then(function () {
      pollState();
    }).catch(function (e) {
      S.dlLocalError = e.message;
      renderDownload();
    });
  }

  // ------------------------------------------------------------------ engine (native)

  function startEngine(model) {
    if (!S.native) return;
    var payload = {};
    if (model) payload.model = model;
    S.engLocalError = '';
    api('/api/server/start', payload).then(function () {
      S.lastSig = '';
      return pollState();
    }).catch(function (e) {
      S.engLocalError = e.message;
      toast(e.message);
      renderEngine();
      pollState();
    });
  }

  function stopEngine() {
    if (!S.native) return;
    S.engLocalError = '';
    api('/api/server/stop', {}).then(function () {
      S.lastSig = '';
      return pollState();
    }).catch(function (e) { toast(e.message); });
  }

  function renderEngine() {
    if (!S.native) return;
    var st = S.info;
    var dot = $('eng-dot'), title = $('eng-title'), detail = $('eng-detail'), errEl = $('eng-error');
    var kv = $('eng-kv'), startBtn = $('btn-engine-start'), stopBtn = $('btn-engine-stop'), hint = $('eng-hint');
    if (!st) return;
    var sv = st.server || {}, rt = st.runtime || {};
    title.className = 'engine-title';
    dot.style.background = '';
    startBtn.hidden = false;
    stopBtn.hidden = true;
    startBtn.disabled = false;
    hint.textContent = rt.engine ? (rt.engine + ' · runs inside the app sandbox, no root.') : '';
    $('server-sub').textContent = (st.backend.mode === 'remote') ? ('remote · ' + hostOf(st.backend.remoteUrl)) : 'on-device';

    if (!rt.available) {
      title.textContent = 'UNAVAILABLE';
      title.classList.add('error');
      dot.style.background = 'var(--err)';
      detail.textContent = rt.reason || 'The on-device engine is not bundled for this device.';
      startBtn.hidden = true;
      errEl.hidden = true;
    } else if (sv.running && sv.ready) {
      title.textContent = 'READY';
      title.classList.add('ready');
      dot.style.background = 'var(--accent)';
      detail.textContent = sv.model + ' · listening on 127.0.0.1:' + sv.port;
      startBtn.hidden = true;
      stopBtn.hidden = false;
    } else if (sv.running) {
      title.textContent = 'LOADING MODEL…';
      title.classList.add('busy');
      dot.style.background = 'var(--warn)';
      detail.textContent = sv.model + ' · threads ' + sv.threads + ' · ctx ' + sv.ctx;
      startBtn.hidden = true;
      stopBtn.hidden = false;
    } else {
      title.textContent = 'STOPPED';
      detail.textContent = sv.error || (sv.model ? 'last model: ' + sv.model : (S.settings.activeModel ? 'last model: ' + S.settings.activeModel : 'no engine running'));
      startBtn.hidden = false;
      startBtn.disabled = !S.settings.activeModel && S.nativeModels.length === 0;
    }
    var localErr = S.engLocalError || '';
    var shownError = localErr || ((sv.error && !sv.running) ? sv.error : '');
    if (shownError) {
      errEl.hidden = false;
      errEl.textContent = shownError;
    } else {
      errEl.hidden = true;
      errEl.textContent = '';
    }

    kv.innerHTML = '';
    function row(k, v) { kv.appendChild(h('div', 'k', k)); kv.appendChild(h('div', 'v', v)); }
    if (rt.available) {
      if (sv.model) row('model', sv.model);
      row('endpoint', 'http://127.0.0.1:' + (sv.port || 18766) + '/v1');
      if (sv.running) {
        row('threads', String(sv.threads) + ' / ' + (st.device ? st.device.cores : '?') + ' cores');
        row('context', String(sv.ctx) + ' tokens');
        if (sv.startedAt) row('uptime', fmtDur(Date.now() - sv.startedAt));
        if (sv.pid > 0) row('pid', String(sv.pid));
      } else if (sv.exitCode != null) {
        row('exit code', String(sv.exitCode));
      }
      if (st.device) row('device', st.device.model + ' · ' + (st.device.ramMb ? Math.round(st.device.ramMb / 1024) + ' GB RAM' : 'RAM ?') + (st.device.storageFreeMb != null ? ' · ' + st.device.storageFreeMb + ' MB free' : ''));
    } else {
      row('device', st.device ? st.device.model + ' · ' + st.device.abis.join(', ') : 'unknown');
    }
  }

  function loadLog() {
    if (!S.native || S.view !== 'server') return;
    api('/api/server/log?lines=160').then(function (j) {
      var pre = $('server-log');
      var v = (j.log || '').replace(/\s+$/, '') || '—';
      if (pre.textContent !== v) {
        var stick = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 30;
        pre.textContent = v;
        if (stick) pre.scrollTop = pre.scrollHeight;
      }
    }).catch(function () { /* ignore */ });
  }

  // ------------------------------------------------------------------ settings

  function modeHint(mode) {
    if (mode === 'remote') return 'Prompts are sent to your remote OpenAI-compatible server. API key is stored only on this device.';
    return 'Prompts run on the bundled on-device engine. Works fully offline — no network needed.';
  }

  function setSeg(mode) {
    var btns = document.querySelectorAll('#seg-mode .seg-btn');
    for (var i = 0; i < btns.length; i++) {
      var b = btns[i];
      var m = b.dataset.mode;
      b.classList.toggle('active', m === mode);
      b.disabled = (m === 'local' && !S.native);
    }
    $('mode-hint').textContent = S.native
      ? modeHint(mode)
      : 'This build chats with a remote OpenAI-compatible server. There is no on-device engine.';
  }

  function renderSettingsModelSelect() {
    if (!S.native) return;
    var sel = $('set-model');
    if (document.activeElement === sel) return;
    var cur = S.settings.activeModel || sel.value || '';
    var seen = {}, names = [];
    function add(n) { if (n && !seen[n]) { seen[n] = true; names.push(n); } }
    (S.nativeModels || []).forEach(function (m) { add(m.name); });
    (S.remoteModels || []).forEach(add);
    add(cur);
    sel.innerHTML = '';
    if (!names.length) {
      var o0 = document.createElement('option');
      o0.value = ''; o0.textContent = '(no models yet)';
      sel.appendChild(o0);
      return;
    }
    for (var i = 0; i < names.length; i++) {
      var o = document.createElement('option');
      o.value = names[i]; o.textContent = names[i];
      sel.appendChild(o);
    }
    if (cur && seen[cur]) sel.value = cur;
  }

  function populateSettingsForm() {
    if (S.native) {
      S.formMode = S.settings.mode;
      setSeg(S.formMode);
      $('set-url').value = S.settings.remoteUrl || '';
      $('set-key').value = S.settings.apiKey || '';
      $('set-threads').value = S.settings.threads;
      $('set-ctx').value = S.settings.ctx;
      $('set-autostart').checked = !!S.settings.autoStart;
      renderSettingsModelSelect();
      $('set-model').value = S.settings.activeModel || ($('set-model').options.length ? $('set-model').options[0].value : '');
      $('settings-sub').textContent = 'backend: ' + S.formMode;
    } else {
      S.formMode = 'remote';
      setSeg('remote');
      $('set-url').value = S.standalone.remoteUrl || '';
      $('set-key').value = S.standalone.apiKey || '';
      $('set-model-id').value = S.standalone.model || '';
      $('set-temp').value = String(S.standalone.temp);
      $('settings-sub').textContent = 'remote';
    }
  }

  function collectNativeSettings() {
    return {
      mode: S.formMode === 'remote' ? 'remote' : 'local',
      remoteUrl: $('set-url').value.trim(),
      apiKey: $('set-key').value.trim(),
      activeModel: $('set-model').value || '',
      threads: clampInt($('set-threads').value, 1, 16, S.settings.threads),
      ctx: clampInt($('set-ctx').value, 512, 32768, S.settings.ctx),
      autoStart: $('set-autostart').checked
    };
  }

  function setTestResult(text, ok) {
    var el = $('test-result');
    el.textContent = text || '';
    el.className = 'hint' + (ok ? ' ok-text' : '');
    el.style.color = ok ? '' : (text ? 'var(--err)' : '');
  }

  async function saveSettings(silent) {
    if (S.native) {
      var payload = collectNativeSettings();
      if (payload.mode === 'remote' && !/^https?:\/\//i.test(payload.remoteUrl)) {
        throw new Error('Remote URL must start with http:// or https://');
      }
      var j = await api('/api/settings', payload);
      S.settings = normalizeSettings(j.settings);
      S.formMode = S.settings.mode;
      S.remoteTriedFor = null;
      S.lastSig = '';
      await pollState();
      if (payload.mode === 'remote') { S.remoteTriedFor = null; maybeAutoFetchRemote(); }
      await refreshModels();
      if (S.view === 'settings') populateSettingsForm();
      if (!silent) toast('Settings saved');
      return S.settings;
    }
    var url = stripSlash($('set-url').value);
    if (url && !/^https?:\/\//i.test(url)) throw new Error('Server URL must start with http:// or https://');
    S.standalone.remoteUrl = url;
    S.standalone.apiKey = $('set-key').value.trim();
    S.standalone.model = $('set-model-id').value.trim();
    S.standalone.temp = clampNum($('set-temp').value, 0, 2, 0.7);
    saveStandalone();
    S.remoteTriedFor = null;
    S.remoteModels = [];
    S.remoteError = '';
    renderHeaderStatus();
    updateChatbar();
    renderChatEmptyHint();
    renderRemoteModels();
    if (S.view === 'settings') populateSettingsForm();
    if (!silent) toast('Settings saved');
    return S.standalone;
  }

  async function onSaveClick() {
    try {
      await saveSettings(false);
      setTestResult('');
    } catch (e) {
      toast(e.message);
      setTestResult(e.message, false);
    }
  }

  async function onTestClick() {
    setTestResult('Testing…', true);
    try {
      if (S.native) {
        var saved = await saveSettings(true);
        if (saved.mode === 'local') {
          var sv = (S.info && S.info.server) || {};
          if (!(S.info && S.info.runtime && S.info.runtime.available)) setTestResult('Saved. On-device engine is not available on this device — use Remote.', false);
          else if (sv.running && sv.ready) setTestResult('Saved. On-device engine is READY (' + sv.model + ').', true);
          else setTestResult('Saved. On-device engine is not running yet — start it from Server.', true);
          return;
        }
        var ctrl = new AbortController();
        var timer = setTimeout(function () { ctrl.abort(); }, 9000);
        try {
          var r = await fetch('/v1/models', { cache: 'no-store', signal: ctrl.signal });
          var t = await r.text();
          if (!r.ok) throw new Error(extractError(t, r.status));
          var j = JSON.parse(t);
          var n = ((j && j.data) || []).length;
          setTestResult('Connected ✓ · ' + n + (n === 1 ? ' model available' : ' models available'), true);
        } catch (e) {
          setTestResult(e.name === 'AbortError' ? 'Timed out reaching the remote server.' : e.message, false);
        } finally { clearTimeout(timer); }
        return;
      }
      var url = stripSlash($('set-url').value);
      if (!url) { setTestResult('Enter a server URL first.', false); return; }
      var ctrl2 = new AbortController();
      var timer2 = setTimeout(function () { ctrl2.abort(); }, 9000);
      var headers = {};
      var key = $('set-key').value.trim();
      if (key) headers['Authorization'] = 'Bearer ' + key;
      try {
        var res = await fetch(url + '/v1/models', { headers: headers, cache: 'no-store', signal: ctrl2.signal });
        var text = await res.text();
        if (!res.ok) throw new Error(extractError(text, res.status));
        var js = JSON.parse(text);
        var arr = (js && (js.data || js.models)) || [];
        var names = arr.map(function (m) { return typeof m === 'string' ? m : (m.id || m.name || ''); }).filter(Boolean);
        S.remoteModels = names;
        S.remoteError = '';
        S.remoteTriedFor = S.standalone.remoteUrl;
        renderRemoteModels();
        renderSettingsModelSelect();
        setTestResult('Connected ✓ · ' + names.length + (names.length === 1 ? ' model available' : ' models available'), true);
      } catch (e) {
        setTestResult((e && e.name === 'AbortError') ? 'Timed out reaching ' + hostOf(url) + '.' : describeNetError(e, hostOf(url)), false);
      } finally { clearTimeout(timer2); }
    } catch (e) {
      setTestResult(e.message, false);
    }
  }

  // ------------------------------------------------------------------ binding

  function bindEvents() {
    var tabs = document.querySelectorAll('.tab');
    for (var i = 0; i < tabs.length; i++) {
      (function (b) { b.addEventListener('click', function () { switchView(b.dataset.tab); }); })(tabs[i]);
    }

    $('btn-send').addEventListener('click', function () {
      if (S.streaming) requestStop(); else sendMessage();
    });
    var ta = $('input');
    ta.addEventListener('input', autoGrow);
    ta.addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) {
        ev.preventDefault();
        if (!S.streaming) sendMessage();
      }
    });
    $('transcript').addEventListener('scroll', function () { S.stick = nearBottom(); });
    $('btn-clear').addEventListener('click', clearChat);

    $('btn-dl').addEventListener('click', onDownloadClick);
    $('btn-dl-clear').addEventListener('click', function () {
      S.dlLocalError = '';
      api('/api/models/download/dismiss', {}).then(function () { return pollState(); }).catch(function (e) { toast(e.message); });
    });
    $('btn-import').addEventListener('click', function () {
      try {
        if (window.LocalForgeNative && window.LocalForgeNative.pickModel) window.LocalForgeNative.pickModel();
        else toast('File import is only available in the Android app');
      } catch (e) { toast('File import unavailable'); }
    });
    $('btn-models-refresh').addEventListener('click', function () { refreshModels(); pollState(); });
    $('btn-remote-refresh').addEventListener('click', function () { S.remoteTriedFor = null; fetchRemoteModels(); });

    $('btn-engine-start').addEventListener('click', function () { startEngine(null); });
    $('btn-engine-stop').addEventListener('click', stopEngine);

    var seg = document.querySelectorAll('#seg-mode .seg-btn');
    for (var k = 0; k < seg.length; k++) {
      (function (b) {
        b.addEventListener('click', function () {
          if (b.disabled) return;
          if (!S.native) return;
          S.formMode = b.dataset.mode === 'remote' ? 'remote' : 'local';
          setSeg(S.formMode);
          if (S.view === 'settings') $('settings-sub').textContent = 'backend: ' + S.formMode;
        });
      })(seg[k]);
    }
    $('btn-save').addEventListener('click', onSaveClick);
    $('btn-test').addEventListener('click', onTestClick);
  }

  // ------------------------------------------------------------------ native hooks

  window.LF = {
    version: VERSION,
    state: S,
    switchView: switchView,
    handleBack: function () {
      if (S.view !== 'chat') { switchView('chat'); return 'handled'; }
      return 'exit';
    },
    onNativeEvent: function (name, data) {
      if (name === 'import-done') {
        S.lastSig = '';
        refreshModels().then(pollState);
      }
    }
  };

  // ------------------------------------------------------------------ boot

  function applyPlatformUI() {
    $('hdr-version').textContent = VERSION;
    $('about-version').textContent = VERSION;
    var label = S.platform === 'android' ? 'Android' : (S.platform === 'ios' ? 'iOS' : 'Web preview');
    $('about-platform').textContent = label;
    $('foot-info').textContent = 'LocalForge ' + VERSION + ' · ' + label + ' · guest mode';
    $('sec-library').hidden = !S.native;
    $('sec-engine').hidden = !S.native;
    $('sec-standalone-note').hidden = S.native;
    $('native-defaults').hidden = !S.native;
    $('standalone-defaults').hidden = S.native;
    var segBtns = document.querySelectorAll('#seg-mode .seg-btn');
    for (var i = 0; i < segBtns.length; i++) {
      if (segBtns[i].dataset.mode === 'local') segBtns[i].disabled = !S.native;
    }
    if (!S.native) {
      $('settings-sub').textContent = 'remote';
      $('server-sub').textContent = 'remote';
    }
  }

  function boot() {
    loadLocal();
    bindEvents();
    setSendState();
    applyPlatformUI();
    populateSettingsForm();
    renderChat();
    renderHeaderStatus();
    detectHost().then(function (host) {
      S.native = host.native;
      S.platform = host.platform;
      S.booted = true;
      applyPlatformUI();
      renderHeaderStatus();
      updateChatbar();
      renderChatEmptyHint();
      populateSettingsForm();
      if (S.native) {
        pollState().then(function () {
          refreshModels();
          if (S.view === 'models' || S.view === 'chat') maybeAutoFetchRemote();
        });
        setInterval(pollState, 1800);
        setInterval(function () { if (S.view === 'server' && S.info && (S.info.server.running || S.info.server.loading)) loadLog(); }, 1500);
      } else {
        renderRemoteModels();
        if (S.view === 'models') maybeAutoFetchRemote();
      }
    });
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
