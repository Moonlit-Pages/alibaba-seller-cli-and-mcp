import test from 'node:test';
import assert from 'node:assert/strict';
import { PassThrough } from 'node:stream';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { setImmediate as flush } from 'node:timers/promises';
import { terminalApprove } from '../lib/codex-local.mjs';
import { FIXED_QUESTION } from '../lib/codex-ask.mjs';

const issued = new Set();
for (const end of ['refusal', 'expired', 'cancelled']) {
  for (const late of ['y', 'yes', 'old code']) {
    test(`${end}: reject buffered and late ${late}, then allow a fresh approval`, { timeout: 5000 }, async () => {
      const input = new PassThrough();
      input.isTTY = true;
      input.isRaw = false;
      input.setRawMode = mode => { input.isRaw = mode; };
      const output = new PassThrough();
      let text = '';
      output.on('data', chunk => { text += chunk; });
      async function prompt(question, controller = new AbortController()) {
        text = '';
        const result = terminalApprove(question, controller.signal, { input, output });
        // Resolve on actual display, not a guessed delay. Early refusal must fail the test.
        const shown = new Promise(resolve => {
          function check() {
            const match = /验证码 ([A-Z0-9]{4})/.exec(text);
            if (match) {
              output.off('data', check);
              resolve(match[1]);
            }
          }
          output.on('data', check);
          check();
        });
        const code = await Promise.race([shown, result.then(() => null)]);
        assert.ok(code, `${question} ended before displaying its code`);
        assert.equal(issued.has(code), false);
        issued.add(code);
        assert.equal(input.isRaw, true);
        return { code, result };
      }
      const controller = new AbortController();
      const first = await prompt('First', controller);
      if (end === 'refusal') input.write('n\n');
      else controller.abort(end);
      assert.equal(await first.result, false);
      assert.equal(input.isRaw, false);

      const stale = late === 'old code' ? first.code : late;
      input.write(stale + '\n');
      text = '';
      assert.equal(await terminalApprove('Buffered', new AbortController().signal, { input, output }), false);
      assert.match(text, /显示前收到的输入/);
      assert.doesNotMatch(text, /验证码/);

      const next = await prompt('Next');
      input.write(stale + '\n');
      assert.equal(await next.result, false);
      assert.doesNotMatch(text, /显示前收到的输入/);
      const fresh = await prompt('Recovery');
      input.write(fresh.code + '\r');
      assert.equal(await fresh.result, true);
      assert.equal(input.isRaw, false);
      assert.equal(input.listenerCount('data'), 0);
      input.end();
    });
  }
}

const source = name => readFileSync(new URL('../workspace/' + name, import.meta.url), 'utf8');

test('refusal and withdrawal restore idle controls and preserve seven populated tabs', async () => {
  const html = source('index.html');
  const tabs = [...html.matchAll(/<section id="([^"]+)"/g)].map(m => m[1]);
  assert.equal(tabs.length, 7);
  const elements = {};
  for (const [, id] of html.matchAll(/\bid="([^"]+)"/g)) {
    elements[id] = {
      hidden: true, value: '', textContent: '', options: [],
      add(option) { this.options.push(option); },
      addEventListener(event, fn) { this[event] = fn; },
      querySelector() { return { click() {} }; },
      replaceChildren() {}, setAttribute() {},
    };
  }
  const e = elements;
  e.seller.value = 'studio';
  e.seller.selectedOptions = [{ textContent: 'studio' }];
  let state, poll;
  const context = {
    document: {
      getElementById: id => e[id], querySelectorAll: () => [],
      querySelector: () => ({ click() {}, focus() {} }), addEventListener() {},
    },
    window: { addEventListener() {}, scrollTo() {} }, Option: class {},
    location: { protocol: 'http:', hostname: '127.0.0.1', hash: '#bridge=' + 'x'.repeat(43) },
    history: { replaceState() {} },
    setTimeout(fn) { poll = fn; return 1; }, clearTimeout() { poll = null; },
    // The page asks the bridge for each attempt's key (GET /codex/keys over XHR) before it creates.
    XMLHttpRequest: class {
      open(method, url) { this.url = url; }
      setRequestHeader() {}
      send() { this.status = 200; this.response = { key: 'k'.repeat(48) }; queueMicrotask(() => this.onload()); }
    },
    async fetch(path) {
      if (path === '/codex/requests') return { status: 201, json: () => ({ id: 'fake' }) };
      if (path.endsWith('/cancel')) state = 'cancelled';
      return { status: 200, json: () => ({ state }) };
    },
  };
  context.SellerDemo = runInNewContext(source('model.js') + '\nSellerDemo');
  const app = context.SellerDemo.create();
  context.SellerDemo.create = () => app;
  runInNewContext(source('app.js'), context);
  runInNewContext(source('bridge.js'), context);
  await app.collect(tab => ({ complete: true, rows: [tab] }));
  const snapshot = () => JSON.stringify([app.view(), app.settings(), tabs.map(tab => app.collection(tab))]);
  assert.equal(new Set(tabs).size, 7);
  for (const tab of tabs) {
    assert.equal(app.collection(tab).state, 'complete');
    assert.deepEqual([...app.collection(tab).rows], [tab]);
  }
  const before = snapshot();
  for (const outcome of ['rejected', 'cancelled']) {
    state = 'awaiting-approval';
    e.codexQuestion.value = outcome;
    e.codexQuestion.input();
    e.codexPreview.click();
    e.codexSend.click();
    await flush();
    assert.equal(e.codexCancel.disabled, false);
    assert.equal(typeof poll, 'function');
    if (outcome === 'cancelled') await e.codexCancel.click();
    else { state = outcome; await poll(); }
    assert.equal(e.codexStatus.textContent, outcome === 'cancelled' ? '失败·取消' : '失败·被拒绝');
    assert.equal(e.codexAnswer.textContent, '');
    assert.equal(e.codexCancel.disabled, true);
    assert.equal(e.codexSend.disabled, false);
    assert.equal(poll, null);
    assert.equal(snapshot(), before);
  }
});

// A bridge boot with a controllable clock and XHRs: a mint is only answered when the test says so, so
// the page's own deadline can be advanced without real time passing.
function mintHarness(protocol = 'http:') {
  const html = source('index.html');
  const elements = {};
  for (const [, id] of html.matchAll(/\bid="([^"]+)"/g)) {
    elements[id] = {
      disabled: false, hidden: true, value: '', textContent: '',
      addEventListener(event, fn) { this[event] = fn; },
      querySelector() { return { click() {} }; },
    };
  }
  const clock = { now: 0, next: 1, timers: new Map() };
  const setTimeoutFake = (fn, ms = 0) => {
    const id = clock.next++;
    clock.timers.set(id, { fn, at: clock.now + ms });
    return id;
  };
  const clearTimeoutFake = id => { clock.timers.delete(id); };
  async function advance(ms) {
    const end = clock.now + ms;
    for (;;) {
      const due = [...clock.timers.entries()].filter(([, timer]) => timer.at <= end)
        .sort((a, b) => a[1].at - b[1].at);
      if (!due.length) break;
      const [id, timer] = due[0];
      clock.timers.delete(id);
      clock.now = timer.at;
      timer.fn();
      await flush();
      await flush();
    }
    clock.now = end;
    await flush();
  }
  const minted = [];
  const calls = [];
  class FakeXhr {
    constructor() { this.aborted = false; minted.push(this); }
    open(method, url) { this.method = method; this.url = url; }
    setRequestHeader() {}
    send() { this.sent = true; }
    abort() {
      if (this.aborted) return;
      this.aborted = true;
      if (this.onabort) this.onabort();
    }
    answer(key) { this.status = 200; this.response = { key }; if (this.onload) this.onload(); }
  }
  const context = {
    document: {
      getElementById: id => elements[id], querySelectorAll: () => [],
      querySelector: () => ({ click() {}, focus() {} }), addEventListener() {},
    },
    window: { addEventListener() {}, scrollTo() {} },
    location: { protocol, hostname: '127.0.0.1', hash: '#bridge=' + 'x'.repeat(43) },
    history: { replaceState() {} },
    setTimeout: setTimeoutFake,
    clearTimeout: clearTimeoutFake,
    XMLHttpRequest: FakeXhr,
    async fetch(path, options = {}) {
      calls.push({ path, method: options.method, body: options.body });
      if (path === '/codex/requests') return { status: 201, json: () => ({ id: 'fake' }) };
      return { status: 200, json: () => ({ state: 'awaiting-approval' }) };
    },
  };
  runInNewContext(source('bridge.js'), context);
  const posts = () => calls.filter(call => call.method === 'POST').length;
  async function send(text) {
    elements.codexQuestion.value = text;
    elements.codexQuestion.input();
    elements.codexPreview.click();
    elements.codexSend.click();
    await flush();
  }
  return { e: elements, minted, calls, posts, advance, send };
}

test('file:// keeps the bridge inert even with a loopback host and a well-formed fragment', () => {
  const { e, minted, calls } = mintHarness('file:');
  assert.equal(e.codexQuestion.value, FIXED_QUESTION);
  assert.match(e.codexStatus.textContent, /不可用/);
  for (const control of [e.codexQuestion, e.codexPreview, e.codexSend, e.codexCancel]) {
    assert.equal(control.disabled, true);
    assert.equal(control.click, undefined);
  }
  assert.equal(minted.length, 0);
  assert.equal(calls.length, 0);
});

test('a mint that never answers times out offline, and its late key can never create', async () => {
  const { e, minted, calls, posts, advance, send } = mintHarness();
  await send('超时问题');
  assert.equal(minted.length, 1, 'one mint in flight');
  assert.equal(e.codexSend.disabled, true, 'Send locked while minting');
  assert.equal(e.codexCancel.disabled, false, 'Cancel is live while minting');

  await advance(4999);
  assert.equal(e.codexStatus.textContent, '确认中…', 'still waiting just under the bound');
  await advance(1);

  assert.equal(e.codexStatus.textContent, '失败·连接丢失·稍后重试', 'timeout reports offline');
  assert.equal(minted[0].aborted, true, 'the mint XHR was aborted');
  assert.equal(posts(), 0, 'no POST on timeout');
  assert.equal(e.codexSend.disabled, false, 'Send unlocked');
  assert.equal(e.codexCancel.disabled, true, 'Cancel is not an option without an attempt');

  // The key the server minted for the aborted request arrives late: it must not create anything.
  minted[0].answer('k'.repeat(48));
  await advance(6000);
  assert.equal(posts(), 0, 'a late reply causes no POST');
  assert.equal(e.codexStatus.textContent, '失败·连接丢失·稍后重试', 'late reply changes no state');
  assert.equal(minted.length, 1, 'the late reply starts no new mint');

  // A manual retry is a fresh attempt: one mint, one create.
  await send('超时问题');
  assert.equal(minted.length, 2, 'retry mints once');
  assert.equal(posts(), 0, 'nothing posted before the key');
  minted[1].answer('j'.repeat(48));
  await flush();
  assert.equal(posts(), 1, 'the retry creates exactly one request');
  assert.equal(calls.filter(call => call.method === 'POST')[0].path, '/codex/requests');
});

test('cancel during the mint aborts it, sends nothing, and ignores a late key', async () => {
  const { e, minted, calls, advance, send } = mintHarness();
  await send('取消问题');
  assert.equal(minted.length, 1);
  await e.codexCancel.click();

  assert.equal(e.codexStatus.textContent, '失败·取消', 'cancelled text without a server call');
  assert.equal(minted[0].aborted, true, 'the mint XHR was aborted');
  assert.equal(calls.length, 0, 'no request of any kind');
  assert.equal(e.codexSend.disabled, false, 'Send unlocked');
  assert.equal(e.codexCancel.disabled, true, 'Cancel closed');

  minted[0].answer('k'.repeat(48));
  await advance(6000);
  assert.equal(calls.length, 0, 'the late key creates nothing');
  assert.equal(e.codexStatus.textContent, '失败·取消', 'the late key changes no state');
  assert.equal(minted.length, 1, 'the late key starts no new mint');
});

test('the panel shows the fixed question read-only and sends only that text', async () => {
  const html = source('index.html');
  assert.ok(html.includes('固定考试题（您只能发送这些）'), 'the fixed-question label is shown');
  const textarea = /<textarea id="codexQuestion"[^>]*>/.exec(html)[0];
  assert.match(textarea, /\breadonly\b/, 'the textarea is read-only');
  assert.equal(/placeholder=/.test(textarea), false, 'nothing invites typing');
  // The page's copy of the text must be the module's constant, character for character.
  assert.ok(source('bridge.js').includes(`const FIXED_QUESTION = '${FIXED_QUESTION}';`),
    'bridge.js holds the same constant');

  const { e, minted, calls, advance } = mintHarness();
  await flush();
  // Loading the page claims nothing and requests nothing: the user must preview, then send.
  assert.equal(e.codexQuestion.value, FIXED_QUESTION);
  assert.equal(e.codexSend.disabled, true, 'Send is shut before a preview');
  assert.equal(calls.length, 0, 'nothing is requested before the user clicks');

  e.codexPreview.click();
  await flush();
  assert.equal(e.codexPreviewText.textContent, FIXED_QUESTION);
  assert.equal(e.codexSend.disabled, false, 'preview unlocks Send');
  assert.equal(calls.length, 0, 'preview alone sends nothing');

  // A changed textarea value cannot become the question: the value and the body are the constant.
  e.codexQuestion.value = 'What is 2 + 2?';
  e.codexQuestion.input();
  assert.equal(e.codexQuestion.value, FIXED_QUESTION, 'the panel snaps back to the fixed question');
  e.codexQuestion.value = 'What is 2 + 2?';
  e.codexPreview.click();
  assert.equal(e.codexPreviewText.textContent, FIXED_QUESTION);
  e.codexSend.click();
  await flush();
  assert.equal(minted.length, 1, 'one key for the attempt');
  assert.equal(calls.length, 0, 'no POST before the key');
  minted[0].answer('k'.repeat(48));
  await flush();
  const posts = calls.filter(call => call.method === 'POST');
  assert.equal(posts.length, 1);
  assert.equal(JSON.parse(posts[0].body).question, FIXED_QUESTION, 'the body is the fixed question');
  await advance(6000);
  assert.equal(e.codexStatus.textContent.includes('成功'), false, 'awaiting approval is not a success');
});
