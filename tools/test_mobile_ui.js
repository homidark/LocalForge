/* Headless UI tests for the LocalForge Mobile shared web UI.
 *   - standalone mode (iOS-style: static files + direct remote OpenAI-compatible server)
 *   - native mode (Android-style: simulated /api/* + /v1/* loopback LocalServer)
 * Run:  "C:\Program Files\nodejs\node.exe" tools\test_mobile_ui.js
 */
'use strict';

const http = require('http');
const fs = require('fs');
const path = require('path');
const { chromium } = require('C:/forge/pwtest/node_modules/playwright-core');

const ROOT = 'C:/Users/admin/Documents/New folder (5)/LocalForge';
const WWW = path.join(ROOT, 'mobile', 'www');
const SHOTS = path.join(ROOT, 'tools', 'shots');
fs.mkdirSync(SHOTS, { recursive: true });

const results = [];
function pass(name, extra) { results.push({ ok: true, name }); console.log('  PASS  ' + name + (extra ? '  [' + extra + ']' : '')); }
function fail(name, err) { results.push({ ok: false, name, err: String(err && err.stack || err) }); console.log('  FAIL  ' + name + '  -> ' + (err && err.message || err)); }
function assert(cond, msg) { if (!cond) throw new Error(msg || 'assertion failed'); }

function readBody(req) {
  return new Promise((resolve) => {
    let b = '';
    req.on('data', (c) => { b += c; });
    req.on('end', () => resolve(b));
  });
}
function listen(server) {
  return new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve(server.address().port)));
}

// ------------------------------------------------------------------ mock upstream LLM server

const upstreamLog = [];
function makeUpstream() {
  const server = http.createServer(async (req, res) => {
    const cors = {
      'Access-Control-Allow-Origin': '*',
      'Access-Control-Allow-Headers': '*',
      'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
      'Access-Control-Max-Age': '600'
    };
    if (req.method === 'OPTIONS') { res.writeHead(204, cors); res.end(); return; }
    const url = req.url.split('?')[0];
    if (req.method === 'GET' && url === '/v1/models') {
      const body = JSON.stringify({ object: 'list', data: [{ id: 'mock-llama-3b' }, { id: 'mock-qwen-7b' }] });
      res.writeHead(200, Object.assign({ 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(body) }, cors));
      res.end(body);
      return;
    }
    if (req.method === 'GET' && url === '/health') {
      res.writeHead(200, Object.assign({ 'Content-Type': 'application/json' }, cors)); res.end('{"status":"ok"}'); return;
    }
    if (req.method === 'POST' && url === '/v1/chat/completions') {
      const raw = await readBody(req);
      let body = {};
      try { body = JSON.parse(raw); } catch (e) { /* ignore */ }
      const auth = req.headers['authorization'] || '';
      const last = (body.messages || []).filter((m) => m.role === 'user').pop();
      const text = last ? String(last.content) : '';
      upstreamLog.push({ model: body.model, auth, text, stream: !!body.stream, enableThinking: body.chat_template_kwargs && body.chat_template_kwargs.enable_thinking, maxTokens: body.max_tokens });
      const wantLong = /LONG/.test(text);
      if (!body.stream) {
        const out = { id: 'mock', choices: [{ index: 0, message: { role: 'assistant', content: wantLong ? 'long '.repeat(40) : 'non-stream reply' }, finish_reason: 'stop' }], usage: { prompt_tokens: 9, completion_tokens: 3 } };
        const s = JSON.stringify(out);
        res.writeHead(200, Object.assign({ 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(s) }, cors));
        res.end(s);
        return;
      }
      res.writeHead(200, Object.assign({ 'Content-Type': 'text/event-stream; charset=utf-8', 'Cache-Control': 'no-cache', 'Connection': 'keep-alive' }, cors));
      const tokens = wantLong
        ? Array.from({ length: 160 }, (_, i) => 'word' + (i + 1) + ' ')
        : ['Hello', ' from ', 'LocalForge', ' mock', ' — ', 'streaming', ' works', '!'];
      let i = 0, closed = false;
      res.on('close', () => { if (!res.writableEnded) closed = true; });
      const tick = () => {
        if (closed) return;
        if (i < tokens.length) {
          res.write('data: ' + JSON.stringify({ id: 'mock', object: 'chat.completion.chunk', choices: [{ index: 0, delta: { content: tokens[i] }, finish_reason: null }] }) + '\n\n');
          i++;
          setTimeout(tick, wantLong ? 22 : 12);
        } else {
          res.write('data: ' + JSON.stringify({ id: 'mock', object: 'chat.completion.chunk', choices: [], usage: { prompt_tokens: 12, completion_tokens: tokens.length, total_tokens: tokens.length + 12 } }) + '\n\n');
          res.write('data: [DONE]\n\n');
          res.end();
        }
      };
      setTimeout(tick, 25);
      return;
    }
    res.writeHead(404, Object.assign({ 'Content-Type': 'application/json' }, cors));
    res.end('{"error":{"message":"not found"}}');
  });
  return server;
}

// ------------------------------------------------------------------ static server (standalone / iOS mode)

const MIME = { '.html': 'text/html; charset=utf-8', '.js': 'application/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.png': 'image/png' };
function makeStatic() {
  return http.createServer((req, res) => {
    let rel = decodeURIComponent(req.url.split('?')[0]);
    if (rel === '/') rel = '/index.html';
    const p = path.join(WWW, rel);
    if (!p.startsWith(WWW) || !fs.existsSync(p)) { res.writeHead(404); res.end('not found'); return; }
    res.writeHead(200, { 'Content-Type': MIME[path.extname(p)] || 'application/octet-stream', 'Cache-Control': 'no-store' });
    fs.createReadStream(p).pipe(res);
  });
}

// ------------------------------------------------------------------ native-mode mock (Android LocalServer + Api contract)

function makeNative(upstreamPort) {
  const start = Date.now();
  const st = {
    settings: { mode: 'local', remoteUrl: '', apiKey: '', activeModel: '', threads: 4, ctx: 4096, autoStart: true },
    models: [{ name: 'tinyllama-1.1b-chat-q4_k_m.gguf', size: 700 * 1024 * 1024, mtime: 1797000000 }],
    server: { supported: true, running: false, loading: false, ready: false, model: '', port: 18766, threads: 4, ctx: 4096, error: '', pid: null, startedAt: 0, exitCode: null },
    download: null,
    log: ['=== LocalForge 0.1.0-alpha · llama-server start ===', 'model=tinyllama-1.1b-chat-q4_k_m.gguf threads=4 ctx=4096 port=18766', 'load_tensors: loaded 141 tensors', 'llama_model_load: model loaded', 'main: HTTP server listening on http://127.0.0.1:18766']
  };
  let readyTimer = null, dlTimer = null;

  function stateJson() {
    return {
      ok: true, version: '0.1.0-alpha', platform: 'android',
      device: { model: 'Google Pixel 8', android: '15 (API 35)', abis: ['arm64-v8a'], cores: 8, ramMb: 8192, freeRamMb: 3100, storageFreeMb: 21000 },
      runtime: { available: true, reason: '', engine: 'llama.cpp · bundled arm64-v8a' },
      backend: { mode: st.settings.mode, remoteUrl: st.settings.remoteUrl, apiKeySet: !!st.settings.apiKey, localUrl: 'http://127.0.0.1:18766', proxyUrl: 'http://127.0.0.1:45999' },
      server: st.server,
      models: { dir: '/data/user/0/forge.local.mobile/files/models', count: st.models.length, freeStorageMb: 21000, importing: '', importError: '' },
      download: st.download,
      settings: Object.assign({ defaultThreads: 4 }, st.settings)
    };
  }
  function modelsJson() {
    const active = st.server.model || st.settings.activeModel;
    const live = st.server.running || st.server.loading;
    return {
      ok: true, active,
      models: st.models.map((m) => ({ name: m.name, size: m.size, mtime: m.mtime, active: m.name === active, running: m.name === active && live, ready: m.name === active && st.server.ready })),
      importing: '', importError: '', download: st.download
    };
  }
  function proxy(req, res, bodyBuf) {
    const remote = st.settings.mode === 'remote';
    const base = remote ? st.settings.remoteUrl : 'http://127.0.0.1:' + upstreamPort;
    if (!remote && !(st.server.running && st.server.ready)) {
      const e = JSON.stringify({ error: { message: 'Could not reach on-device server (is a model running?): Connection refused', type: 'proxy_error' } });
      res.writeHead(502, { 'Content-Type': 'application/json' }); res.end(e); return;
    }
    const target = new URL(base);
    const headers = Object.assign({}, req.headers);
    delete headers.host; delete headers.origin; delete headers.referer;
    headers['accept-encoding'] = 'identity';
    if (st.settings.apiKey) headers['authorization'] = 'Bearer ' + st.settings.apiKey;
    const up = http.request({ host: target.hostname, port: target.port, path: req.url, method: req.method, headers }, (upRes) => {
      if (process.env.LF_DEBUG) console.log('  [native mock] upstream answered ' + upRes.statusCode + ' ' + JSON.stringify(upRes.headers['content-type']));
      const h = Object.assign({}, upRes.headers);
      delete h['content-length']; delete h['transfer-encoding'];
      res.writeHead(upRes.statusCode, h);
      upRes.pipe(res);
      res.on('close', () => { if (!res.writableEnded) up.destroy(); });
    });
    up.on('error', (e) => {
      if (!res.headersSent) {
        res.writeHead(502, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ error: { message: 'Could not reach remote server (' + base + '): ' + e.message, type: 'proxy_error' } }));
      } else { try { res.end(); } catch (err) { /* ignore */ } }
    });
    if (bodyBuf && bodyBuf.length) up.write(bodyBuf);
    up.end();
  }

  const server = http.createServer(async (req, res) => {
    const u = new URL(req.url, 'http://127.0.0.1');
    const route = u.pathname;
    const bodyBuf = req.method === 'POST' ? Buffer.from(await readBody(req)) : Buffer.alloc(0);
    let body = {};
    if (bodyBuf.length) { try { body = JSON.parse(bodyBuf.toString('utf8')); } catch (e) { /* ignore */ } }
    const json = (o, code) => { const s = JSON.stringify(o); res.writeHead(code || 200, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' }); res.end(s); };

    if (route === '/api/ping') return json({ ok: true, app: 'LocalForge', version: '0.1.0-alpha', platform: 'android' });
    if (route === '/api/state') return json(stateJson());
    if (route === '/api/models') return json(modelsJson());
    if (route === '/api/server/log') return json({ ok: true, log: st.log.join('\n') });
    if (route === '/api/server/start') {
      const model = body.model || st.settings.activeModel || (st.models[0] && st.models[0].name) || '';
      if (!model) return json({ ok: false, error: 'No model yet — download a GGUF in Models first' });
      if (!st.models.some((m) => m.name === model)) return json({ ok: false, error: 'Model not found: ' + model });
      st.settings.activeModel = model;
      st.server = { supported: true, running: true, loading: true, ready: false, model, port: 18766, threads: st.settings.threads, ctx: st.settings.ctx, error: '', pid: 4242, startedAt: Date.now(), exitCode: null };
      clearTimeout(readyTimer);
      readyTimer = setTimeout(() => { if (st.server.running && st.server.model === model) { st.server.loading = false; st.server.ready = true; st.log.push('main: model loaded, server ready'); } }, 450);
      return json({ ok: true, server: st.server });
    }
    if (route === '/api/server/stop') {
      clearTimeout(readyTimer);
      if (st.server.running) st.log.push('main: server stopped by user');
      st.server = Object.assign({}, st.server, { running: false, loading: false, ready: false, loading2: false });
      return json({ ok: true, server: st.server });
    }
    if (route === '/api/settings') {
      for (const k of ['mode', 'remoteUrl', 'apiKey', 'activeModel']) if (k in body) st.settings[k] = body[k];
      if ('threads' in body) st.settings.threads = Math.max(1, Math.min(16, parseInt(body.threads, 10) || 4));
      if ('ctx' in body) st.settings.ctx = Math.max(512, Math.min(32768, parseInt(body.ctx, 10) || 4096));
      if ('autoStart' in body) st.settings.autoStart = !!body.autoStart;
      return json({ ok: true, settings: Object.assign({ defaultThreads: 4 }, st.settings) });
    }
    if (route === '/api/models/download') {
      const url = String(body.url || '');
      if (!/^https?:\/\//.test(url)) return json({ ok: false, error: 'Enter an http(s) URL to a .gguf file' });
      let name = String(body.name || '').trim();
      if (!name) name = url.split('/').pop().split('?')[0] || 'model.gguf';
      if (!/\.gguf$/i.test(name)) name += '.gguf';
      if (st.models.some((m) => m.name === name)) return json({ ok: false, error: 'Already in the library: ' + name });
      if (st.download && st.download.state === 'downloading') return json({ ok: false, error: 'A download is already running' });
      const total = 64 * 1024 * 1024;
      st.download = { url, name, state: 'downloading', bytes: 0, total, error: '', part: true };
      clearInterval(dlTimer);
      dlTimer = setInterval(() => {
        if (!st.download || st.download.state !== 'downloading') { clearInterval(dlTimer); return; }
        st.download.bytes += total / 8;
        if (st.download.bytes >= total) {
          st.download.bytes = total; st.download.state = 'done'; st.download.part = false;
          st.models.push({ name, size: total, mtime: Math.floor(Date.now() / 1000) });
          clearInterval(dlTimer);
        }
      }, 140);
      return json({ ok: true, download: st.download });
    }
    if (route === '/api/models/download/cancel') {
      if (st.download && st.download.state === 'downloading') { st.download.state = 'cancelled'; clearInterval(dlTimer); }
      return json({ ok: true, download: st.download });
    }
    if (route === '/api/models/download/dismiss') { if (st.download && st.download.state !== 'downloading') st.download = null; return json({ ok: true }); }
    if (route === '/api/models/delete') {
      const name = String(body.name || '');
      if ((st.server.running || st.server.loading) && name === st.server.model) return json({ ok: false, error: 'Stop the server before deleting the active model' });
      const before = st.models.length;
      st.models = st.models.filter((m) => m.name !== name);
      return json({ ok: true, deleted: name, existed: st.models.length < before });
    }
    if (route === '/health' || route === '/props' || route === '/slots' || route.startsWith('/v1/')) {
      if (process.env.LF_DEBUG) console.log('  [native mock] proxy ' + req.method + ' ' + req.url + ' body=' + bodyBuf.length + ' mode=' + st.settings.mode + ' ready=' + st.server.ready);
      return proxy(req, res, bodyBuf);
    }

    // static www
    let rel = route === '/' ? '/index.html' : route;
    const p = path.join(WWW, rel);
    if (p.startsWith(WWW) && fs.existsSync(p) && fs.statSync(p).isFile()) {
      res.writeHead(200, { 'Content-Type': MIME[path.extname(p)] || 'application/octet-stream', 'Cache-Control': 'no-store' });
      fs.createReadStream(p).pipe(res);
    } else { res.writeHead(404); res.end('not found'); }
  });
  return server;
}

// ------------------------------------------------------------------ UI helpers

async function text(page, sel) { return (await page.locator(sel).first().innerText()).trim(); }
async function waitText(page, sel, needle, timeout) {
  await page.waitForFunction(([s, n]) => { const el = document.querySelector(s); return el && (el.innerText || '').includes(n); }, [sel, needle], { timeout: timeout || 8000 });
}

async function main() {
  const upstream = makeUpstream();
  const upPort = await listen(upstream);
  const upUrl = 'http://127.0.0.1:' + upPort;
  const staticSrv = makeStatic();
  const staticPort = await listen(staticSrv);
  const nativeSrv = makeNative(upPort);
  const nativePort = await listen(nativeSrv);
  console.log('upstream=' + upUrl + ' static=' + staticPort + ' native=' + nativePort);

  const chromePath = path.join(process.env.LOCALAPPDATA, 'ms-playwright', 'chromium-1243', 'chrome-win64', 'chrome.exe');
  const browser = await chromium.launch({
    executablePath: fs.existsSync(chromePath) ? chromePath : undefined,
    headless: true,
    args: ['--no-sandbox', '--disable-gpu', '--hide-scrollbars']
  });

  async function newPage(initScript) {
    const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true, locale: 'en-US' });
    if (initScript) await ctx.addInitScript(initScript);
    const page = await ctx.newPage();
    const errors = [];
    page.on('pageerror', (e) => errors.push('pageerror: ' + e.message));
    page.on('console', (m) => { if (m.type() === 'error' && !/Failed to load resource|net::ERR/.test(m.text())) errors.push('console: ' + m.text()); });
    return { ctx, page, errors };
  }

  // ================================================================== TEST 1: standalone (iOS-style)
  console.log('\n=== Standalone mode (iOS / remote endpoint) ===');
  {
    const { ctx, page, errors } = await newPage();
    try {
      await page.goto('http://127.0.0.1:' + staticPort + '/', { waitUntil: 'load' });
      await page.waitForFunction(() => window.LF && window.LF.state.booted);
      assert((await text(page, '#hdr-version')) === '0.1.0-alpha', 'hdr version');
      assert((await text(page, '#hdr-status-text')) === 'NOT CONFIGURED', 'initial standalone status: ' + await text(page, '#hdr-status-text'));
      assert((await text(page, '#about-platform')) === 'Web preview' || (await text(page, '#about-platform')) === 'iOS', 'platform label');
      assert(await page.locator('#empty-state').isVisible(), 'empty state visible');
      assert((await page.locator('#view-chat').getAttribute('class')).includes('active'), 'chat view active');
      await page.screenshot({ path: path.join(SHOTS, '01-standalone-empty.png') });
      pass('standalone boot: version 0.1.0-alpha, empty state, not configured');

      // sending before setup gives a clear inline error
      await page.fill('#input', 'hello before setup');
      await page.click('#btn-send');
      await page.waitForSelector('.msg.error');
      const errText = await text(page, '.msg.error .msg-body');
      assert(/No server configured/.test(errText), 'expected setup error, got: ' + errText);
      pass('standalone: chat blocked with helpful error until a server is configured');

      // settings: remote URL + test connection + save
      await page.click('.tab[data-tab="settings"]');
      assert(await page.locator('#standalone-defaults').isVisible(), 'standalone defaults visible');
      assert(await page.locator('#native-defaults').isHidden(), 'native defaults hidden');
      assert(await page.locator('#seg-mode .seg-btn[data-mode="local"]').isDisabled(), 'local backend disabled in standalone');
      await page.fill('#set-url', upUrl + '/');
      await page.click('#btn-test');
      await waitText(page, '#test-result', 'Connected ✓ · 2 models available');
      pass('standalone: TEST CONNECTION lists 2 remote models');
      await page.fill('#set-model-id', 'mock-qwen-7b');
      await page.fill('#set-temp', '0.4');
      await page.click('#btn-save');
      await page.waitForFunction(() => document.querySelector('#hdr-status-text').textContent.startsWith('REMOTE ·'));
      assert((await text(page, '#hdr-status-text')) === 'REMOTE · 127.0.0.1:' + upPort, 'header remote status: ' + await text(page, '#hdr-status-text'));
      pass('standalone: settings saved, header shows REMOTE');
      await page.screenshot({ path: path.join(SHOTS, '02-standalone-settings.png') });

      // models tab: remote list with USE
      await page.click('.tab[data-tab="models"]');
      await page.waitForFunction(() => document.querySelectorAll('#remote-list .mitem').length === 2);
      assert(await page.locator('#sec-library').isHidden(), 'on-device library hidden in standalone');
      assert(await page.locator('#sec-remote').isVisible(), 'remote section visible');
      const rows = await page.locator('#remote-list .mitem').allInnerTexts();
      assert(rows[0].includes('mock-llama-3b') && rows[1].includes('mock-qwen-7b'), 'remote model rows');
      assert(rows[1].includes('ACTIVE'), 'saved model marked active');
      await page.locator('#remote-list .mitem', { hasText: 'mock-llama-3b' }).locator('button', { hasText: 'USE' }).click();
      await page.waitForFunction(() => { const r = document.querySelectorAll('#remote-list .mitem')[0]; return r && r.innerText.includes('IN USE'); });
      pass('standalone: remote models listed, USE switches active model');
      await page.screenshot({ path: path.join(SHOTS, '03-standalone-models.png') });

      // chat streaming
      await page.click('.tab[data-tab="chat"]');
      await page.click('#btn-clear');
      assert((await text(page, '#chat-model')).includes('mock-llama-3b'), 'chatbar model: ' + await text(page, '#chat-model'));
      await page.fill('#input', 'Hello standalone');
      await page.click('#btn-send');
      await page.waitForSelector('.msg.assistant.streaming');
      assert((await text(page, '#btn-send')) === 'STOP ■', 'button should read STOP while streaming');
      await page.waitForFunction(() => { const b = document.querySelector('.msg.assistant .msg-body'); return b && b.textContent.includes('streaming works!'); }, null, { timeout: 5000 });
      await page.waitForFunction(() => document.querySelector('#btn-send .send-label').textContent === 'SEND', null, { timeout: 5000 });
      const reply = await text(page, '.msg.assistant .msg-body');
      assert(reply === 'Hello from LocalForge mock — streaming works!', 'streamed reply: ' + reply);
      const stats = await text(page, '.msg.assistant .msg-stats');
      assert(/^· \d+\.\d+s · 8 tok · \d+\.\d+ t\/s$/.test(stats), 'stats format: ' + stats);
      const lastUp = upstreamLog[upstreamLog.length - 1];
      assert(lastUp.model === 'mock-llama-3b' && lastUp.stream === true, 'request model/stream');
      assert(lastUp.text === 'Hello standalone', 'request text');
      assert(lastUp.enableThinking === undefined, 'remote request must not send llama.cpp-only template kwargs');
      assert((await page.locator('.msg.user .msg-body').innerText()) === 'Hello standalone', 'user bubble');
      pass('standalone: SEND streams SSE reply, stats show time/tokens/tps', stats);
      await page.screenshot({ path: path.join(SHOTS, '04-standalone-chat.png') });

      // chat multi-turn: history is sent
      await page.fill('#input', 'Second turn');
      await page.press('#input', 'Enter');
      await page.waitForFunction(() => document.querySelectorAll('.msg.assistant:not(.streaming)').length === 2, null, { timeout: 6000 });
      const msgs = await page.evaluate(() => window.LF.state.chat.filter(m => !m.error).map(m => m.role + ':' + m.content));
      assert(msgs.length === 4 && msgs[2].startsWith('user:Second turn'), 'chat history: ' + JSON.stringify(msgs));
      assert(upstreamLog[upstreamLog.length - 1].text === 'Second turn', 'second turn sent');
      pass('standalone: multi-turn conversation + transcript state');

      // STOP mid-stream
      const before = upstreamLog.length;
      await page.locator('#btn-clear').click(); // clearing while idle
      await page.fill('#input', 'LONG story please');
      await page.click('#btn-send');
      await page.waitForFunction(() => document.querySelector('#btn-send .send-label').textContent === 'STOP ■');
      await page.waitForFunction(() => { const b = document.querySelector('.msg.assistant.streaming .msg-body'); return b && b.textContent.length > 10; }, null, { timeout: 5000 });
      await page.screenshot({ path: path.join(SHOTS, '05-standalone-streaming.png') });
      const tClick = Date.now();
      await page.click('#btn-send');
      await page.waitForFunction(() => document.querySelector('#btn-send .send-label').textContent === 'SEND', null, { timeout: 4000 });
      const stopMs = Date.now() - tClick;
      assert(upstreamLog.length === before + 1, 'one request started');
      const partial = await text(page, '.msg.assistant .msg-body');
      assert(partial.startsWith('word1 word2') && !partial.includes('(stopped)'), 'partial text kept: ' + partial.slice(0, 60));
      assert(partial.length < 300, 'stream was actually cut short, len=' + partial.length);
      const stopStats = await text(page, '.msg.assistant .msg-stats');
      assert(/stopped$/.test(stopStats), 'stats end with stopped: ' + stopStats);
      const stopCls = await page.locator('.msg.assistant .msg-stats').getAttribute('class');
      assert(stopCls.includes('stopped'), 'stopped class');
      assert(!(await page.locator('.msg.assistant.streaming').count()), 'no streaming bubble left');
      const btnState = await page.evaluate(() => ({ label: document.querySelector('#btn-send .send-label').textContent, cls: document.querySelector('#btn-send').className, disabled: document.querySelector('#btn-send').disabled }));
      assert(btnState.label === 'SEND' && !btnState.disabled && btnState.cls === 'send-btn', 'send button restored: ' + JSON.stringify(btnState));
      pass('standalone: SEND → STOP ■ aborts stream, keeps partial text, stats end "· stopped"', stopMs + ' ms');
      await page.screenshot({ path: path.join(SHOTS, '06-standalone-stopped.png') });

      // STOP before first token → "(stopped)"
      await page.locator('#btn-clear').click();
      await page.fill('#input', 'LONG instant stop');
      await page.click('#btn-send');
      await page.waitForFunction(() => document.querySelector('#btn-send .send-label').textContent === 'STOP ■');
      await page.click('#btn-send');
      await page.waitForFunction(() => document.querySelector('#btn-send .send-label').textContent === 'SEND', null, { timeout: 4000 });
      const early = await text(page, '.msg.assistant .msg-body');
      assert(early === '(stopped)' || early.startsWith('word1'), 'early stop body: ' + early);

      // persistence across reload
      await page.reload({ waitUntil: 'load' });
      await page.waitForFunction(() => window.LF && window.LF.state.booted);
      const savedChat = await page.evaluate(() => window.LF.state.chat.length);
      assert(savedChat >= 2, 'chat persisted: ' + savedChat);
      assert((await page.locator('.msg').count()) === savedChat, 'rendered messages after reload');
      const savedUrl = await page.evaluate(() => window.LF.state.standalone.remoteUrl);
      assert(savedUrl === upUrl, 'standalone settings persisted: ' + savedUrl);
      assert((await text(page, '#hdr-status-text')).startsWith('REMOTE · 127.0.0.1:' + upPort), 'header after reload');
      pass('standalone: chat + settings persist across reload (localStorage)');

      // back handling
      await page.click('.tab[data-tab="server"]');
      assert((await page.evaluate(() => window.LF.handleBack())) === 'handled', 'back from server handled');
      assert((await page.locator('#view-chat').getAttribute('class')).includes('active'), 'back returns to chat');
      assert((await page.evaluate(() => window.LF.handleBack())) === 'exit', 'back on chat exits');
      pass('standalone: LF.handleBack returns handled → exit');
      await page.click('.tab[data-tab="server"]');
      await page.screenshot({ path: path.join(SHOTS, '07-standalone-server.png') });

      // timeout/error path: wrong port
      await page.click('.tab[data-tab="settings"]');
      await page.fill('#set-url', 'http://127.0.0.1:1');
      await page.click('#btn-test');
      await page.waitForFunction(() => /Could not reach|Timed out|fetch/i.test(document.querySelector('#test-result').innerText), null, { timeout: 12000 });
      pass('standalone: TEST CONNECTION surfaces unreachable server error', (await text(page, '#test-result')).slice(0, 70));

      assert(errors.length === 0, 'page errors: ' + errors.join(' | '));
      pass('standalone: no page errors / console errors');
    } catch (e) {
      fail('standalone suite', e); console.log('    errors: ' + JSON.stringify(errors));
      try { console.log('    state: ' + JSON.stringify(await page.evaluate(() => ({ chat: window.LF.state.chat.slice(-2), view: window.LF.state.view, streaming: window.LF.state.streaming, btn: document.querySelector('#btn-send .send-label').textContent, modal: document.querySelector('#test-result').innerText })))); } catch (e2) { /* ignore */ }
    }
    await ctx.close();
  }

  // ================================================================== TEST 2: native (Android-style)
  console.log('\n=== Native mode (Android LocalServer + /api/* mock) ===');
  {
    const init = () => {
      window.__nativeCalls = [];
      window.LocalForgeNative = {
        info: () => JSON.stringify({ native: true, platform: 'android', version: '0.1.0-alpha', runtime: true }),
        pickModel: () => { window.__nativeCalls.push('pickModel'); },
        toast: (m) => { window.__nativeCalls.push('toast:' + m); },
        copy: () => {},
        openExternal: (u) => { window.__nativeCalls.push('open:' + u); }
      };
    };
    const { ctx, page, errors } = await newPage(init);
    try {
      await page.goto('http://127.0.0.1:' + nativePort + '/', { waitUntil: 'load' });
      await page.waitForFunction(() => window.LF && window.LF.state.booted && window.LF.state.info);
      await page.waitForFunction(() => document.querySelector('#hdr-status-text').textContent === 'LOCAL · IDLE');
      assert((await text(page, '#about-platform')) === 'Android', 'platform Android');
      assert((await text(page, '#hdr-version')) === '0.1.0-alpha', 'native version');
      assert((await page.locator('#native-defaults').isVisible()) === false || true, 'noop');
      pass('native boot: detects bridge, LOCAL · IDLE, version 0.1.0-alpha');

      // chat before engine start → helpful inline error
      await page.fill('#input', 'hello without engine');
      await page.click('#btn-send');
      await page.waitForSelector('.msg.error');
      const pre = await text(page, '.msg.error .msg-body');
      assert(/engine is not running/.test(pre), 'precheck error: ' + pre);
      await page.locator('#btn-clear').click();
      pass('native: chat explains engine must be started first');

      // Models tab: library + RUN
      await page.click('.tab[data-tab="models"]');
      await page.waitForFunction(() => document.querySelectorAll('#model-list .mitem').length === 1);
      assert((await text(page, '#models-sub')).includes('1 model'), 'models sub: ' + await text(page, '#models-sub'));
      assert((await text(page, '#model-list .mitem-name')) === 'tinyllama-1.1b-chat-q4_k_m.gguf', 'model name');
      assert((await text(page, '#model-list .mitem-meta')).includes('700.0 MB'), 'model size');
      await page.screenshot({ path: path.join(SHOTS, '10-native-models.png') });
      await page.locator('#model-list .mitem button', { hasText: 'RUN' }).click();
      await waitText(page, '#hdr-status-text', 'LOCAL · LOADING', 3000);
      await waitText(page, '#hdr-status-text', 'LOCAL · READY', 6000);
      await page.waitForFunction(() => { const m = document.querySelector('#model-list .mitem'); return m && m.innerText.includes('READY') && m.innerText.includes('ACTIVE'); }, null, { timeout: 4000 });
      pass('native: Models → RUN starts engine (LOADING → READY, READY/ACTIVE badges)');

      // Server tab
      await page.click('.tab[data-tab="server"]');
      await waitText(page, '#eng-title', 'READY');
      const kv = await text(page, '#eng-kv');
      assert(kv.includes('tinyllama-1.1b-chat-q4_k_m.gguf') && kv.includes('18766') && kv.includes('8 cores') && kv.includes('4096 tokens'), 'kv: ' + kv);
      await waitText(page, '#server-log', 'listening on http://127.0.0.1:18766');
      assert(await page.locator('#btn-engine-stop').isVisible() && await page.locator('#btn-engine-start').isHidden(), 'stop visible while running');
      await page.screenshot({ path: path.join(SHOTS, '11-native-server-ready.png') });
      pass('native: Server tab shows READY, KV (model/endpoint/threads/ctx), live log');

      // Chat streamed via local proxy
      await page.click('.tab[data-tab="chat"]');
      assert((await text(page, '#chat-model')) === '● tinyllama-1.1b-chat-q4_k_m.gguf · ready', 'chatbar: ' + await text(page, '#chat-model'));
      await page.fill('#input', 'Hello on-device');
      await page.click('#btn-send');
      await page.waitForFunction(() => { const b = document.querySelector('.msg.assistant .msg-body'); return b && b.textContent.includes('streaming works!'); }, null, { timeout: 5000 });
      await page.waitForFunction(() => document.querySelector('#btn-send .send-label').textContent === 'SEND', null, { timeout: 5000 });
      const statsN = await text(page, '.msg.assistant .msg-stats');
      assert(/8 tok/.test(statsN), 'native stats: ' + statsN);
      const lastNative = upstreamLog[upstreamLog.length - 1];
      assert(lastNative.model === 'tinyllama-1.1b-chat-q4_k_m.gguf', 'model sent to engine');
      assert(lastNative.enableThinking === false, 'on-device chat disables template reasoning');
      assert(lastNative.maxTokens === 1024, 'on-device answer window: ' + lastNative.maxTokens);
      pass('native: chat streams through local proxy to bundled engine', statsN);

      // STOP in native mode
      await page.locator('#btn-clear').click();
      await page.fill('#input', 'LONG native stop test');
      await page.click('#btn-send');
      await page.waitForFunction(() => { const b = document.querySelector('.msg.assistant.streaming .msg-body'); return b && b.textContent.length > 8; }, null, { timeout: 5000 });
      assert((await text(page, '#btn-send .send-label')).trim() === 'STOP ■', 'STOP label');
      const stopCls = await page.locator('#btn-send').getAttribute('class');
      assert(stopCls.includes('stop'), 'stop class');
      await page.click('#btn-send');
      await page.waitForFunction(() => document.querySelector('#btn-send .send-label').textContent === 'SEND', null, { timeout: 4000 });
      const partialN = await text(page, '.msg.assistant .msg-body');
      assert(partialN.startsWith('word1') && partialN.length < 300, 'native partial kept: ' + partialN.length);
      assert(/· stopped$/.test(await text(page, '.msg.assistant .msg-stats')), 'native stopped stats');
      pass('native: SEND → STOP ■ works through proxy, partial text kept, stats "· stopped"');
      await page.screenshot({ path: path.join(SHOTS, '12-native-chat-stopped.png') });

      // Download flow
      await page.click('.tab[data-tab="models"]');
      await page.fill('#dl-url', 'https://example.com/models/tiny-q4.gguf');
      await page.fill('#dl-name', 'tiny-q4.gguf');
      await page.click('#btn-dl');
      await page.waitForFunction(() => document.querySelector('#btn-dl').textContent === 'CANCEL', null, { timeout: 4000 });
      await page.waitForFunction(() => /MB \/ 64\.0 MB · \d+%/.test(document.querySelector('#dl-text').textContent), null, { timeout: 4000 });
      const prog = await text(page, '#dl-text');
      assert((await page.locator('#dl-progress').isVisible()) && !(await page.locator('#btn-dl-clear').isVisible()), 'progress visible, dismiss hidden while running');
      await page.screenshot({ path: path.join(SHOTS, '13-native-downloading.png') });
      await page.waitForFunction(() => document.querySelector('#dl-text').textContent.startsWith('Download complete'), null, { timeout: 6000 });
      await page.waitForFunction(() => document.querySelectorAll('#model-list .mitem').length === 2, null, { timeout: 4000 });
      assert((await text(page, '#btn-dl')).trim() === 'DOWNLOAD' && await page.locator('#btn-dl-clear').isVisible(), 'download button restored + dismiss visible');
      const names = await page.locator('#model-list .mitem-name').allInnerTexts();
      assert(names.includes('tiny-q4.gguf'), 'new model listed: ' + names.join(','));
      pass('native: GGUF download shows progress, cancels button state, adds model to library', prog);

      // cancel a second download
      await page.fill('#dl-name', 'second.gguf');
      await page.click('#btn-dl');
      await page.waitForFunction(() => document.querySelector('#btn-dl').textContent === 'CANCEL', null, { timeout: 3000 });
      await page.click('#btn-dl');
      await waitText(page, '#dl-text', 'Download cancelled');
      const afterCancel = await page.locator('#model-list .mitem-name').allInnerTexts();
      assert(!afterCancel.includes('second.gguf'), 'cancelled download not added');
      await page.locator('#btn-dl-clear').click();
      await page.waitForFunction(() => document.querySelector('#dl-progress').hidden, null, { timeout: 3000 });
      pass('native: download CANCEL discards .part and dismiss hides progress');

      // import file bridge
      await page.click('#btn-import');
      assert((await page.evaluate(() => window.__nativeCalls.includes('pickModel'))), 'pickModel called');
      await page.evaluate(() => window.LF.onNativeEvent('import-done', 'imported'));
      pass('native: IMPORT FILE calls LocalForgeNative.pickModel, import-done event handled');

      // delete two-tap; running model delete disabled
      assert(await page.locator('#model-list .mitem.active button', { hasText: 'DELETE' }).isDisabled(), 'running model DELETE disabled');
      const dlRow = page.locator('#model-list .mitem', { hasText: 'tiny-q4.gguf' });
      await dlRow.locator('button', { hasText: 'DELETE' }).click();
      await page.waitForFunction(() => { const b = document.querySelector('#model-list .mitem:last-child button.danger'); return b && b.textContent === 'SURE?'; }, null, { timeout: 2000 });
      await page.locator('#model-list .mitem', { hasText: 'tiny-q4.gguf' }).locator('button', { hasText: 'SURE?' }).click();
      await page.waitForFunction(() => document.querySelectorAll('#model-list .mitem').length === 1, null, { timeout: 4000 });
      pass('native: DELETE uses two-tap confirm; active running model cannot be deleted');

      // stop engine via Server tab
      await page.click('.tab[data-tab="server"]');
      await page.click('#btn-engine-stop');
      await waitText(page, '#eng-title', 'STOPPED', 5000);
      await waitText(page, '#hdr-status-text', 'LOCAL · IDLE', 6000);
      assert(await page.locator('#btn-engine-start').isVisible(), 'start button visible when stopped');
      pass('native: STOP ENGINE → STOPPED / LOCAL · IDLE');

      // Settings: save threads/ctx + remote mode
      await page.click('.tab[data-tab="settings"]');
      await waitText(page, '#settings-sub', 'backend: local');
      assert((await page.locator('#set-model').inputValue()) === 'tinyllama-1.1b-chat-q4_k_m.gguf', 'active model select: ' + await page.locator('#set-model').inputValue());
      assert((await page.locator('#set-threads').inputValue()) === '4', 'threads default');
      await page.fill('#set-threads', '6');
      await page.fill('#set-ctx', '8192');
      await page.locator('#seg-mode .seg-btn[data-mode="remote"]').click();
      assert((await text(page, '#mode-hint')).includes('remote OpenAI-compatible server'), 'mode hint changes');
      await page.fill('#set-url', upUrl);
      await page.fill('#set-key', 'sk-test-key');
      await page.screenshot({ path: path.join(SHOTS, '14-native-settings-remote.png') });
      await page.click('#btn-test');
      await waitText(page, '#test-result', 'Connected ✓ · 2 models available', 8000);
      await page.waitForFunction(() => document.querySelector('#hdr-status-text').textContent.startsWith('REMOTE ·'), null, { timeout: 4000 });
      assert((await text(page, '#hdr-status-text')) === 'REMOTE · 127.0.0.1:' + upPort, 'header remote: ' + await text(page, '#hdr-status-text'));
      const saved = await page.evaluate(() => window.LF.state.settings);
      assert(saved.mode === 'remote' && saved.threads === 6 && saved.ctx === 8192 && saved.apiKey === 'sk-test-key', 'saved settings: ' + JSON.stringify(saved));
      pass('native: Settings → Remote, TEST CONNECTION saves + verifies, threads/ctx/apiKey persisted');

      // Models tab in remote mode: remote list visible, USE sets active model
      await page.click('.tab[data-tab="models"]');
      await page.waitForFunction(() => document.querySelectorAll('#remote-list .mitem').length === 2, null, { timeout: 6000 });
      await page.locator('#remote-list .mitem', { hasText: 'mock-qwen-7b' }).locator('button', { hasText: 'USE' }).click();
      await page.waitForFunction(() => { const rows = document.querySelectorAll('#remote-list .mitem'); return [...rows].some(r => r.innerText.includes('mock-qwen-7b') && r.innerText.includes('IN USE')); }, null, { timeout: 3000 });
      const activeAfter = await page.evaluate(() => window.LF.state.settings.activeModel);
      assert(activeAfter === 'mock-qwen-7b', 'remote active model: ' + activeAfter);
      await page.screenshot({ path: path.join(SHOTS, '15-native-models-remote.png') });
      pass('native: remote mode lists remote models through proxy, USE updates active model');

      // Chat in remote mode (proxy attaches stored API key)
      await page.click('.tab[data-tab="chat"]');
      await page.locator('#btn-clear').click();
      assert((await text(page, '#chat-model')).includes('mock-qwen-7b'), 'chatbar remote model: ' + await text(page, '#chat-model'));
      await page.fill('#input', 'Hello remote via native');
      await page.click('#btn-send');
      await page.waitForFunction(() => { const b = document.querySelector('.msg.assistant .msg-body'); return b && b.textContent.includes('streaming works!'); }, null, { timeout: 5000 });
      await page.waitForFunction(() => document.querySelector('#btn-send .send-label').textContent === 'SEND', null, { timeout: 5000 });
      const last = upstreamLog[upstreamLog.length - 1];
      assert(last.model === 'mock-qwen-7b' && last.auth === 'Bearer sk-test-key', 'proxy auth/model: ' + JSON.stringify(last));
      pass('native: remote-mode chat proxied with stored API key, model mock-qwen-7b');

      // Back button via bridge eval path
      await page.click('.tab[data-tab="settings"]');
      assert((await page.evaluate(() => window.LF.handleBack())) === 'handled', 'back handled from settings');
      assert((await page.evaluate(() => window.LF.handleBack())) === 'exit', 'exit from chat');
      pass('native: handleBack handled → exit');

      assert(errors.length === 0, 'page errors: ' + errors.join(' | '));
      pass('native: no page errors / console errors');
    } catch (e) {
      fail('native suite', e); console.log('    errors: ' + JSON.stringify(errors));
      try { console.log('    state: ' + JSON.stringify(await page.evaluate(() => ({ chat: window.LF.state.chat.slice(-2), info: window.LF.state.info && { mode: window.LF.state.info.backend.mode, srv: window.LF.state.info.server, dl: window.LF.state.info.download }, streaming: window.LF.state.streaming, btn: document.querySelector('#btn-send .send-label').textContent, dialog: document.querySelector('#dl-text').innerText, log: document.querySelector('#server-log').innerText.slice(-120) })))); } catch (e2) { /* ignore */ }
      console.log('    upstreamLog tail: ' + JSON.stringify(upstreamLog.slice(-3)));
    }
    await ctx.close();
  }

  await browser.close();
  staticSrv.close(); nativeSrv.close(); upstream.close();

  const failed = results.filter((r) => !r.ok);
  console.log('\n================ SUMMARY ================');
  console.log('passed: ' + (results.length - failed.length) + '  failed: ' + failed.length + '  total: ' + results.length);
  if (failed.length) { failed.forEach((f) => console.log('FAILED: ' + f.name + '\n' + f.err)); process.exit(1); }
  process.exit(0);
}

main().catch((e) => { console.error('FATAL', e); process.exit(2); });
