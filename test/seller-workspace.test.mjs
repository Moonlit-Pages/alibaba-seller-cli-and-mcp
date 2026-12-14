import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

const source = file => readFileSync(new URL('../workspace/' + file, import.meta.url), 'utf8');
const model = runInNewContext(source('model.js') + '\nSellerDemo;');

test('seller changes isolate conversations and simulated Alibaba verification', () => {
  const workspace = model.create();
  workspace.ask('messages');
  assert.equal(workspace.check('demo-app', 'demo-secret'), true);
  workspace.select('market');
  assert.equal(workspace.view().history.length, 0);
  assert.equal(workspace.view().checked, false);
  workspace.ask('products');
  workspace.select('studio');
  assert.equal(workspace.view().checked, true);
  assert.match(workspace.view().history[0][0], /询问/);
  workspace.clear();
  assert.equal(workspace.view().history.length, 0);
  workspace.select('market');
  assert.match(workspace.view().history[0][0], /产品/);
  assert.equal(model.create().view().checked, false);
});

test('verification accepts only exact Alibaba fixtures and never returns keys', () => {
  const workspace = model.create();
  const fixture = ['demo-app', 'demo-secret'];
  for (let i = 0; i < fixture.length; i++) {
    assert.equal(workspace.check(...fixture), true);
    const wrong = [...fixture];
    wrong[i] = 'not-a-fixture';
    assert.equal(workspace.check(...wrong), false);
    assert.equal(workspace.view().checked, false);
    assert.doesNotMatch(JSON.stringify(workspace.view()), /not-a-fixture|demo-/);
  }
  assert.equal(workspace.check('demo-app'), false);
  assert.equal(workspace.view().checked, false);
});

test('chat renders canonical intents, drops unknown input and bounds its history', () => {
  const workspace = model.create();
  for (const [input, topic] of [['留言', 'messages'], ['产品', 'products'], ['本周成就', 'performance'], ['吉他', 'general']]) {
    const intent = model.intent(input + ' <unknown-value>');
    assert.equal(intent, topic);
    workspace.ask(intent);
  }
  assert.doesNotMatch(JSON.stringify(workspace.view()), /unknown-value/);
  for (let i = 0; i < 31; i++) workspace.ask('products');
  assert.equal(workspace.view().history.length, 30);
  workspace.view().history[0][0] = 'modified';
  assert.match(workspace.view().history[0][0], /产品/);
});

test('unknown seller and topic are rejected without changing state', () => {
  const workspace = model.create();
  const before = workspace.view();
  for (const id of ['__proto__', 'constructor', 'other', '']) {
    assert.throws(() => workspace.select(id));
    assert.throws(() => workspace.ask(id));
  }
  assert.deepEqual(workspace.view(), before);
});

test('offline surface blocks requests and forms, masks all credential inputs and avoids persistence', () => {
  const html = source('index.html');
  assert.match(html, /default-src 'none'/);
  // The only network target is the same-origin local bridge page (workspace/bridge.js). From file://
  // there is no same origin, so 'self' allows nothing there.
  assert.match(html, /connect-src 'self'/);
  assert.match(html, /script-src 'self'/);
  assert.match(html, /form-action 'none'/);
  assert.doesNotMatch(html, /<form|(?:href|src)="https?:/);
  const inputs = html.match(/<input[^>]+>/g);
  assert.deepEqual(inputs.map(input => input.match(/id="([^"]+)"/)[1]), ['appKey', 'appSecret']);
  for (const input of inputs) {
    assert.match(input, /type="password"/);
    assert.match(input, /autocomplete="off"/);
    assert.doesNotMatch(input, / name=| value=/);
  }
  assert.doesNotMatch(source('app.js') + source('model.js'),
    /localStorage|sessionStorage|indexedDB|document\.cookie|console\.|innerHTML|fetch\(|XMLHttpRequest|sendBeacon|WebSocket/);
});

test('seven ordered links map one-to-one to sections with closed fragment routing', () => {
  const html = source('index.html');
  const links = [...html.matchAll(/<a href="#([^"]+)"[^>]*><svg[^>]*>.*?<\/svg>([^<]+)<\/a>/g)];
  assert.deepEqual(links.map(link => link[2]), [
    'Chat', 'Ops Data', 'Buyer List', 'Message Node', 'Product Data', 'Ads Data', 'Settings',
  ]);
  const routes = ['chat', 'ops-data', 'buyer-list', 'message-node', 'product-data', 'ads-data', 'settings'];
  assert.deepEqual(links.map(link => link[1]), routes);
  assert.deepEqual([...html.matchAll(/<section id="([^"]+)"/g)].map(match => match[1]), routes);
  for (const id of routes) assert.equal(model.route('#' + id), id);
  for (const hash of ['', '#constructor', '#appSecret', '#settings?', '#%73ettings', '#ads-data/']) {
    assert.equal(model.route(hash), 'chat');
  }
  assert.match(source('app.js'), /addEventListener\('hashchange', navigate\)/);
});

test('model subscriptions are unavailable even after simulated Alibaba verification', () => {
  const html = source('index.html');
  for (const model of ['Codex', 'Claude']) {
    assert.ok(html.includes('<dt>' + model + '</dt><dd>未连接/不可用</dd>'));
  }
  assert.doesNotMatch(html + source('app.js') + source('model.js'), /apiKey|provider|demo-anthropic|demo-openai/i);
  const workspace = model.create();
  assert.equal(workspace.check('demo-app', 'demo-secret'), true);
  assert.deepEqual(Object.keys(workspace.view()).sort(), ['checked', 'history']);
});

test('all icon references resolve and each data page has its own empty state', () => {
  const html = source('index.html');
  for (const [, id] of html.matchAll(/<use href="#([^"]+)"/g)) {
    assert.ok(html.includes('<symbol id="' + id + '"'), id);
  }
  const headings = [...html.matchAll(/class="empty">.*?<h2>([^<]+)<\/h2>/g)].map(match => match[1]);
  assert.equal(new Set(headings).size, 5);
});

test('Message Node starts on the flow, with list views secondary and no invented inbox totals', () => {
  const panel = source('index.html').match(/<section id="message-node"[^>]*>([\s\S]*?)<\/section>/)[1];
  assert.match(panel, /aria-pressed="true">消息流<\/button>/);
  assert.match(panel, /没有建立消息流/);
  assert.match(panel, /完整消息[\s\S]*未答复的/);
  const workspace = model.create();
  workspace.ask('messages');
  assert.match(workspace.view().history[0][1], /尚未收集/);
});

test('six explicit setting choices preview without applying, then commit once each', () => {
  const workspace = model.create();
  const choices = { period: 'month', buyer: 'follow', flow: 'review', product: 'second', ads: 'cost', timezone: 'utc' };
  for (const [field, value] of Object.entries(choices)) {
    const before = workspace.settings();
    const draft = workspace.preview(field, value);
    assert.equal(draft.before, before.values[field]);
    assert.equal(draft.value, value);
    assert.equal(draft.version, before.version);
    assert.ok(Object.isFrozen(draft));
    assert.deepEqual(workspace.settings(), before);
    assert.equal(workspace.confirm({ ...draft }), false);
    assert.equal(workspace.confirm(draft), true);
    assert.equal(workspace.confirm(draft), false);
    assert.equal(workspace.settings().version, before.version + 1);
    assert.equal(workspace.preview(field, value), null);
  }
  workspace.clear();
  assert.deepEqual({ ...workspace.settings().values }, choices);
  assert.equal(workspace.view().checked, false);
  assert.equal(model.create().settings().version, 0);
});

test('cancellation, replacing a draft, invalid choices and seller changes invalidate the previous preview', () => {
  const workspace = model.create();
  for (const action of [
    () => workspace.cancel(), () => workspace.preview('ads', 'cost'),
    () => workspace.select('market'), () => workspace.preview('period', 'week'),
    () => workspace.preview('constructor', 'month'), () => workspace.preview('product', '__proto__'),
    () => workspace.preview('flow', 'unrecognized'), () => workspace.preview('period', ['month']),
  ]) {
    const draft = workspace.preview('period', 'month');
    action();
    assert.equal(workspace.confirm(draft), false);
    workspace.select('studio');
    assert.equal(workspace.confirm(draft), false);
    assert.equal(workspace.settings().version, 0);
  }
});

test('seller-specific single-step recovery is a preview and requires separate confirmation', () => {
  const workspace = model.create();
  workspace.confirm(workspace.preview('ads', 'conversion'));
  workspace.confirm(workspace.preview('buyer', 'new'));
  const recovery = workspace.restore();
  assert.equal(recovery.restore, true);
  assert.equal(recovery.value, 'all');
  assert.equal(workspace.settings().values.buyer, 'new');
  workspace.cancel();
  assert.equal(workspace.confirm(recovery), false);
  workspace.select('market');
  assert.equal(workspace.restore(), null);
  assert.equal(workspace.settings().values.ads, 'both');
  workspace.confirm(workspace.preview('timezone', 'utc'));
  workspace.select('studio');
  assert.equal(workspace.settings().values.timezone, 'seoul');
  assert.equal(workspace.confirm(workspace.restore()), true);
  assert.equal(workspace.settings().version, 3);
  assert.equal(workspace.settings().values.buyer, 'all');
  assert.equal(workspace.settings().values.ads, 'conversion');
  assert.equal(workspace.settings().canRestore, false);
  assert.equal(workspace.restore(), null);
  workspace.select('market');
  assert.equal(workspace.settings().values.timezone, 'utc');
  assert.equal(workspace.settings().canRestore, true);
});

test('flow is a detached node and edge snapshot, with no send operation', () => {
  const workspace = model.create();
  assert.equal(workspace.settings().graph.nodes.length, 0);
  workspace.confirm(workspace.preview('flow', 'review'));
  const { graph, values } = workspace.settings();
  assert.deepEqual(Array.from(graph.nodes, node => node.kind), ['trigger', 'draft', 'review', 'end']);
  assert.equal(graph.edges.length, graph.nodes.length - 1);
  for (const [i, edge] of graph.edges.entries()) {
    assert.equal(edge.from, graph.nodes[i].id);
    assert.equal(edge.to, graph.nodes[i + 1].id);
  }
  values.flow = 'none';
  graph.nodes[1].label = 'not-a-fixture';
  graph.edges.length = 0;
  assert.deepEqual(workspace.settings().graph, model.graph('review'));
  workspace.confirm(workspace.restore());
  assert.equal(workspace.settings().graph.edges.length, 0);
});

test('ambiguous chat cannot set values and raw text never reaches a snapshot', () => {
  const workspace = model.create();
  for (const request of ['广告费用变化', '消息流恢复', '更改期间']) {
    const topic = model.intent(request + ' unknown-value');
    assert.equal(topic, 'clarify');
    workspace.ask(topic);
  }
  assert.equal(workspace.preview('product', 'unknown-value'), null);
  assert.equal(workspace.confirm(null), false);
  assert.equal(workspace.settings().version, 0);
  assert.doesNotMatch(JSON.stringify([workspace.view(), workspace.settings()]), /unknown-value/);
});

test('all six Message Node presets route every path through human review exactly once', () => {
  const ids = new Set();
  for (const step of ['draft', 'summary']) {
    for (const branch of ['all', 'product', 'repeat']) {
      const id = model.flowId(step, branch);
      ids.add(id);
      assert.ok(Object.hasOwn(model.fields.flow.options, id));
      const { nodes, edges } = model.graph(id);
      const visited = new Set();
      const paths = [];
      function walk(node, path) {
        assert.ok(!path.includes(node), 'no cycles');
        visited.add(node);
        const next = edges.filter(edge => edge.from === node);
        if (!next.length) {
          assert.equal(node, 'end');
          assert.equal(path.at(-1), 'review');
          paths.push(path);
        }
        for (const edge of next) walk(edge.to, [...path, node]);
      }
      walk('start', []);
      assert.deepEqual(visited, new Set(nodes.map(node => node.id)));
      assert.equal(paths.length, branch === 'all' ? 1 : 2);
      assert.equal(paths.filter(path => path.includes(step)).length, 1);
      if (branch !== 'all') {
        assert.equal(edges.find(edge => edge.when === 'default').to, 'review');
        assert.equal(edges.find(edge => edge.when === 'match').to, step);
      }
    }
  }
  assert.equal(ids.size, 6);
  assert.equal(model.flowId('send', 'all'), null);
  assert.equal(model.flowId('draft', 'unknown'), null);
  assert.equal(model.create().preview('flow', 'product-send'), null);
});

test('Chat and Message Node share confirmed versions and rollback, not pending seller edits', () => {
  const workspace = model.create();
  assert.ok(workspace.confirm(workspace.preview('flow', 'review')));
  const next = model.flowId('summary', 'product');
  const cancelled = workspace.preview('flow', next);
  workspace.cancel();
  assert.equal(workspace.confirm(cancelled), false);
  assert.equal(workspace.settings().values.flow, 'review');
  const pending = workspace.preview('flow', next);
  workspace.select('market');
  assert.equal(workspace.settings().values.flow, 'none');
  assert.equal(workspace.settings().canRestoreFlow, false);
  workspace.select('studio');
  assert.equal(workspace.confirm(pending), false);
  assert.ok(workspace.confirm(workspace.preview('flow', next)));
  assert.equal(workspace.settings().version, 2);
  assert.equal(workspace.settings().canRestoreFlow, true);
  const restore = workspace.restore();
  assert.equal(restore.value, 'review');
  assert.equal(workspace.settings().graph.branch, 'product');
  assert.ok(workspace.confirm(restore));
  assert.equal(workspace.settings().version, 3);
  assert.equal(workspace.settings().graph.branch, 'all');
  assert.equal(workspace.settings().canRestoreFlow, false);
  assert.ok(workspace.confirm(workspace.preview('flow', next)));
  assert.ok(workspace.confirm(workspace.preview('ads', 'cost')));
  assert.equal(workspace.settings().canRestoreFlow, false);
  assert.equal(workspace.settings().canRestore, true);
});

const tabs = ['chat', 'ops-data', 'buyer-list', 'message-node', 'product-data', 'ads-data', 'settings'];
const complete = (...rows) => ({ complete: true, rows });

test('only verified empty tabs display actual zero, even with empty partial pages', async () => {
  const app = model.create();
  for (const tab of tabs) assert.equal(app.collection(tab).label, '未收集');
  await app.collect(tab => {
    if (tab === 'chat') return { rows: [], complete: false };
    if (tab === 'ops-data') return complete();
    if (tab === 'buyer-list') return { complete: true };
    return complete('sample');
  });
  assert.equal(app.collection('chat').label, '部分');
  assert.equal(app.collection('ops-data').label, '实际为 0 项');
  assert.equal(app.collection('buyer-list').label, '未收集');
  assert.equal(app.collection('settings').label, '收集完成 · 1 项');
});

test('retry skips successes including zero and retains partial rows across failures', async () => {
  const app = model.create();
  await app.collect(tab => {
    if (tab === 'ads-data') throw Error('offline');
    if (tab === 'product-data') return { complete: false, rows: ['first'] };
    return tab === 'chat' ? complete() : complete('saved');
  });
  const calls = [];
  await app.collect(async tab => { calls.push(tab); throw Error('offline'); });
  assert.deepEqual(calls.sort(), ['ads-data', 'product-data']);
  assert.equal(app.collection('product-data').label, '部分 · 1 项');
  assert.equal(app.collection('ads-data').label, '未收集');
  await app.collect(() => complete('first', 'second'));
  assert.deepEqual([...app.collection('product-data').rows], ['first', 'second']);
  assert.deepEqual([...app.collection('settings').rows], ['saved']);
  await app.collect(tab => calls.push(tab));
  assert.equal(calls.length, 2);
});

test('switch clears all seven tabs and ignores late results even after switching back', async () => {
  const app = model.create();
  await app.collect(tab => ({ complete: tab !== 'chat', rows: ['studio'] }));
  for (const tab of tabs) assert.equal(app.collection(tab).rows[0], 'studio');
  let finish;
  const pending = app.collect(() => new Promise(resolve => { finish = resolve; }));
  app.select('market');
  for (const tab of tabs) {
    assert.equal(app.collection(tab).label, '未收集');
    assert.equal(app.collection(tab).rows.length, 0);
  }
  await app.collect(() => complete('market'));
  for (const tab of tabs) assert.deepEqual([...app.collection(tab).rows], ['market']);
  app.select('studio');
  finish(complete('late'));
  await pending;
  for (const tab of tabs) assert.equal(app.collection(tab).label, '未收集');
});
