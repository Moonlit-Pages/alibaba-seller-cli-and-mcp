// Keep only closed-set choices and simulated status, never input text or credentials.
const SellerDemo = (() => {
  const routes = ['chat', 'ops-data', 'buyer-list', 'message-node', 'product-data', 'ads-data', 'settings'];
  function route(hash) {
    return routes.find(id => hash === '#' + id) || 'chat';
  }
  const topics = Object.freeze({
    messages: ['检查未答复的询问', '由于尚未收集对话历史记录，因此无法确认未答复的查询。'],
    products: ['请告知我产品状态', '由于产品尚未同步，无法检查销售状态。'],
    performance: ['总结本周的成果', '本周没有表现数据。未收集的指标不计为 0。'],
    clarify: ['请求屏幕设置', '我应该更改哪一项以及如何更改？只有您选择并确认的商品才会反映给该卖家。'],
    general: ['其他要求', '无法区分请求。您对查询、产品状态或每周表现感到好奇吗？'],
  });
  function intent(text) {
    if (/设置|更改|更改|更改|期间|广告|流程|时区|恢复/.test(text)) return 'clarify';
    if (/询价|留言|回复/.test(text)) return 'messages';
    if (/产品|库存/.test(text)) return 'products';
    if (/每周|本周|成就|成果|业绩|表现|销售/.test(text)) return 'performance';
    return 'general';
  }

  // Both editors select the same closed set; review and termination are not editable.
  const steps = Object.freeze({ draft: '答复草稿', summary: '询价摘要' });
  const branches = Object.freeze({ all: '如有任何询问', product: '产品规格查询', repeat: '重新询问' });
  const flows = new Map();
  const flowOptions = { none: '无' };
  for (const [step, action] of Object.entries(steps)) {
    for (const [branch, condition] of Object.entries(branches)) {
      const id = branch === 'all' && step === 'draft' ? 'review' : branch + '-' + step;
      flows.set(id, Object.freeze({ step, branch }));
      flowOptions[id] = id === 'review' ? '查询审核（模拟）' : condition + ' · ' + action;
    }
  }
  function flowId(step, branch) {
    for (const [id, spec] of flows) {
      if (spec.step === step && spec.branch === branch) return id;
    }
    return null;
  }
  const fields = Object.freeze({
    period: { label: 'Ops Data·聚合期', options: { week: '过去 7 天', month: '过去 30 天' } },
    buyer: { label: 'Buyer List · 询价步骤', options: { all: '每一步', new: '新询盘', follow: '后续回应' } },
    flow: { label: 'Message Node · 消息流程', options: flowOptions },
    product: { label: 'Product Data · 产品展示', options: { all: '完整产品', first: '模拟产品01', second: '模拟产品02' } },
    ads: { label: 'Ads Data · 广告指标', options: { both: '成本/转换', cost: '成本', conversion: '过渡' } },
    timezone: { label: 'Settings · 共同时区', options: { seoul: '首尔 (KST)', utc: 'UTC' } },
  });
  for (const field of Object.values(fields)) {
    Object.freeze(field.options);
    Object.freeze(field);
  }

  function graph(flow) {
    if (!flows.has(flow)) return { nodes: [], edges: [] };
    const { step, branch } = flows.get(flow);
    const split = branch !== 'all';
    return {
      step, branch,
      nodes: [
        { id: 'start', kind: 'trigger', label: '询价到达' },
        ...(split ? [{ id: 'condition', kind: 'condition', label: branches[branch] }] : []),
        { id: step, kind: step, label: steps[step] },
        { id: 'review', kind: 'review', label: '代表审查' },
        { id: 'end', kind: 'end', label: '结尾' },
      ],
      edges: [
        { from: 'start', to: split ? 'condition' : step },
        ...(split ? [
          { from: 'condition', to: step, when: 'match' },
          { from: 'condition', to: 'review', when: 'default' },
        ] : []),
        { from: step, to: 'review' }, { from: 'review', to: 'end' },
      ],
    };
  }

  // Each load returns a page of stable demo row IDs and an explicit completion flag.
  function collectionSession() {
    const pages = new Map();
    let busy = false;
    function collection(tab) {
      const page = pages.get(tab);
      const rows = [...(page?.rows || [])];
      const state = !page ? 'uncollected' : !page.complete ? 'partial' : rows.length ? 'complete' : 'zero';
      const label = {
        uncollected: '未收集', partial: rows.length ? '部分 · ' + rows.length + ' 项' : '部分',
        complete: '收集完成 · ' + rows.length + ' 项', zero: '实际为 0 项',
      }[state];
      return { state, label, rows };
    }
    async function collect(load) {
      if (busy) return;
      busy = true;
      try {
        await Promise.all(routes.map(async tab => {
          const prior = pages.get(tab);
          if (prior?.complete) return;
          if (!prior) pages.set(tab, null);
          try {
            const { rows, complete } = await load(tab, prior !== undefined);
            if (!Array.isArray(rows) || typeof complete !== 'boolean' ||
                !rows.every(id => typeof id === 'string' && id.length)) return;
            pages.set(tab, { complete, rows: new Set([...(prior?.rows || []), ...rows]) });
          } catch {
            // An unavailable page cannot establish zero or invalidate earlier rows.
          }
        }));
      } finally {
        busy = false;
      }
    }
    return { collection, collect, status: () => ({
      busy, started: pages.size > 0, done: routes.every(tab => pages.get(tab)?.complete),
    }) };
  }

  function create() {
    const sellers = new Map(['studio', 'market'].map(id => [id, {
      history: [], checked: false, version: 0, previous: null,
      values: { period: 'week', buyer: 'all', flow: 'none', product: 'all', ads: 'both', timezone: 'seoul' },
    }]));
    let current = sellers.get('studio');
    let session = collectionSession();
    let pending = null;
    function preview(field, value, restore = false) {
      pending = null;
      if (typeof field !== 'string' || !Object.hasOwn(fields, field) ||
          typeof value !== 'string' || !Object.hasOwn(fields[field].options, value) ||
          value === current.values[field]) return null;
      pending = Object.freeze({ field, value, before: current.values[field], version: current.version, restore });
      return pending;
    }
    return {
      select(id) {
        pending = null;
        if (!sellers.has(id)) throw new Error('未注册的模拟卖家');
        // Late promises can only update their detached session, even on A → B → A.
        if (current !== sellers.get(id)) session = collectionSession();
        current = sellers.get(id);
      },
      collection(tab) { return session.collection(tab); },
      collect(load) { return session.collect(load); },
      collectionStatus() { return session.status(); },
      view() {
        return { checked: current.checked, history: current.history.map(id => [...topics[id]]) };
      },
      settings() {
        return { values: { ...current.values }, version: current.version,
          canRestore: !!current.previous, canRestoreFlow: current.previous?.field === 'flow',
          graph: graph(current.values.flow) };
      },
      preview(field, value) { return preview(field, value); },
      cancel() { pending = null; },
      restore() {
        return preview(current.previous?.field, current.previous?.value, true);
      },
      confirm(draft) {
        if (!pending || draft !== pending || draft.version !== current.version) return false;
        current.previous = draft.restore ? null : { field: draft.field, value: draft.before };
        current.values[draft.field] = draft.value;
        current.version++;
        pending = null;
        return true;
      },
      ask(id) {
        if (!Object.hasOwn(topics, id) || typeof id !== 'string') throw new Error('错误的话题');
        current.history.push(id);
        if (current.history.length > 30) current.history.shift();
      },
      clear() { current.history = []; },
      check(key, secret) {
        current.checked = key === 'demo-app' && secret === 'demo-secret';
        return current.checked;
      },
    };
  }
  return { create, intent, route, fields, graph, flowId, steps, branches };
})();
