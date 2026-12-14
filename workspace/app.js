(() => {
  const $ = id => document.getElementById(id);
  const workspace = SellerDemo.create();
  const keys = [$('appKey'), $('appSecret')];
  const pages = document.querySelectorAll('nav a');
  const menu = $('menu');
  const question = $('question');
  const seller = $('seller');
  const history = $('history');
  const { fields } = SellerDemo;
  const editor = $('editor');
  const field = $('field');
  const choice = $('choice');
  const flowEmpty = $('message-node').querySelector('.empty');
  let draft = null;

  function discard() {
    workspace.cancel();
    draft = null;
    if (editor.open) editor.close();
  }

  function scrub() {
    discard();
    if (!$('flowPanel').hidden) renderFlow();
    $('applied').textContent = '';
    for (const input of keys) input.value = '';
    question.value = '';
    $('send').disabled = true;
    $('notice').textContent = '';
  }

  function renderCollection() {
    const tab = SellerDemo.route(location.hash);
    const { busy, started, done } = workspace.collectionStatus();
    $('collectionState').textContent = '模拟数据· ' + workspace.collection(tab).label;
    $('collect').disabled = busy || done;
    $('collect').textContent = busy ? '收集' : done ? '完成 完成' : started ? '重试不完整的选项卡' : '完整的模拟集合';
  }

  $('collect').addEventListener('click', async () => {
    const round = workspace.collect((tab, retry) => {
      if (tab === 'ads-data' && !retry) throw Error('模拟收集失败');
      if (tab === 'product-data') return { complete: retry, rows: [retry ? 'second' : 'first'] };
      return { complete: true, rows: [] };
    });
    renderCollection();
    await round;
    renderCollection();
  });

  function render() {
    renderCollection();
    const state = workspace.view();
    $('status').textContent = state.checked ? 'Alibaba模拟检查' : 'Alibaba未连接';
    $('context').textContent = seller.selectedOptions[0].textContent + ' · 销售运营演示';
    $('intro').hidden = state.history.length !== 0;
    history.hidden = !state.history.length;
    $('reset').hidden = $('chat').hidden || !state.history.length;
    history.replaceChildren();
    for (const pair of state.history) {
      for (const text of pair) {
        const line = document.createElement('p');
        line.textContent = text;
        history.append(line);
      }
    }
    history.scrollTop = history.scrollHeight;
  }

  function navigate() {
    scrub();
    menu.setAttribute('aria-expanded', 'false');
    const active = SellerDemo.route(location.hash);
    const title = document.querySelector('h1');
    for (const link of pages) {
      const id = link.hash.slice(1);
      $(id).hidden = id !== active;
      if (id === active) {
        link.setAttribute('aria-current', 'page');
        title.textContent = link.textContent;
      } else link.removeAttribute('aria-current');
    }
    render();
    title.focus({ preventScroll: true });
    window.scrollTo(0, 0);
  }
  menu.addEventListener('click', () => {
    menu.setAttribute('aria-expanded', String(menu.getAttribute('aria-expanded') !== 'true'));
  });
  $('navigation').addEventListener('click', event => {
    if (event.target.closest('a')?.hash === location.hash) {
      event.preventDefault();
      navigate();
    }
  });
  window.addEventListener('hashchange', navigate);

  const label = (key, value) => fields[key].options[value];
  function path(graph) {
    const main = graph.nodes.map(node => node.label).join(' → ');
    return graph.branch === 'all' ? main : main + ' · 如有其他疑问，将由负责人进行审核。';
  }
  for (const [id, spec] of Object.entries(fields)) field.add(new Option(spec.label, id));

  function showPreview(next) {
    draft = next;
    $('confirm').disabled = !draft;
    $('confirm').textContent = draft?.restore ? '已确认康复' : '已确认';
    $('preview').textContent = !draft ? '预览 · 请选择更改项目和值。' :
      label(draft.field, draft.before) + ' → ' + label(draft.field, draft.value);
    if (draft?.field === 'flow' && draft.value !== 'none') {
      $('preview').textContent += ' · ' + path(SellerDemo.graph(draft.value)) + ' （不包邮）';
    }
  }
  function loadChoices(restore = null) {
    if (!restore) workspace.cancel();
    showPreview(restore);
    choice.replaceChildren(new Option('选择值', ''));
    choice.disabled = !field.value;
    if (!field.value) return;
    const current = workspace.settings().values[field.value];
    for (const [id, text] of Object.entries(fields[field.value].options)) {
      if (id !== current) choice.add(new Option(text, id));
    }
    if (restore) choice.value = restore.value;
    else $('preview').textContent = '现在 · ' + label(field.value, current);
  }
  function openDraft() {
    const state = workspace.settings();
    $('draftSeller').textContent = seller.selectedOptions[0].textContent + ' · 版本 ' + state.version + ' · 刷新时重置';
    $('restore').disabled = !state.canRestore;
    field.value = '';
    loadChoices();
    editor.showModal();
  }
  $('draft').addEventListener('click', openDraft);
  field.addEventListener('change', () => loadChoices());
  choice.addEventListener('change', () => showPreview(workspace.preview(field.value, choice.value)));
  $('restore').addEventListener('click', () => {
    const previous = workspace.restore();
    if (!previous) return;
    field.value = previous.field;
    loadChoices(previous);
  });
  $('cancel').addEventListener('click', discard);
  editor.addEventListener('cancel', discard);
  $('confirm').addEventListener('click', () => {
    if (!workspace.confirm(draft)) {
      showPreview(null);
      $('preview').textContent = '草案已经过期。请重新选择。';
      return;
    }
    $('applied').textContent = fields[draft.field].label + ' · ' + label(draft.field, draft.value) +
      (draft.restore ? ' 恢复完成' : ' 申请完成');
    discard();
    applySettings();
  });

  function applySettings() {
    const { values } = workspace.settings();
    const timezone = label('timezone', values.timezone);
    $('timezone').textContent = timezone;
    $('buyer-list').querySelector('p').textContent = label('buyer', values.buyer);
    $('product-data').querySelector('p').textContent = label('product', values.product) + ' · 曝光、点击、询价';
    $('ads-data').querySelector('p').textContent = '按活动 ' + label('ads', values.ads) + ' · ' + timezone + ' · 只读';
    document.querySelector('[data-period="' + values.period + '"]').click();
    $('message-node').querySelector('.filters button').click();
  }

  for (const [id, text] of Object.entries(SellerDemo.steps)) $('step').add(new Option(text, id));
  for (const [id, text] of Object.entries(SellerDemo.branches)) $('branch').add(new Option(text, id));
  $('step').options[0].disabled = true;

  function drawFlow(graph) {
    $('flowSteps').replaceChildren();
    $('flowFigure').hidden = !graph.nodes.length;
    flowEmpty.hidden = !!graph.nodes.length;
    flowEmpty.querySelector('h2').textContent = '没有建立消息流';
    flowEmpty.querySelector('p').textContent = '与注册节点没有连接';
    for (const node of graph.nodes) {
      const row = document.createElement('li');
      row.className = node.kind;
      if (node.id === graph.step && graph.branch !== 'all') {
        row.className = 'split';
        const match = document.createElement('span');
        const fallback = document.createElement('span');
        match.textContent = '适用· ' + node.label;
        fallback.textContent = '其他 · 立即审核';
        row.append(match, fallback);
      } else row.textContent = node.label;
      $('flowSteps').append(row);
    }
  }
  function renderFlow() {
    const state = workspace.settings();
    const next = draft?.field === 'flow' ? draft : null;
    const graph = next ? SellerDemo.graph(next.value) : state.graph;
    $('step').value = graph.step || '';
    $('step').disabled = !!next?.restore;
    $('branch').value = graph.branch || 'all';
    $('branch').disabled = !graph.step || !!next?.restore;
    $('flowVersion').textContent = '模拟流程/版本 ' + state.version + (next
      ? (next.restore ? ' · 恢复预览： ' : ' · 预览： ') + label('flow', next.before) + ' → ' + label('flow', next.value)
      : ' · ' + label('flow', state.values.flow));
    $('flowRestore').hidden = !state.canRestoreFlow || !!next;
    $('flowCancel').hidden = $('flowConfirm').hidden = !next;
    $('flowConfirm').disabled = !next;
    $('flowConfirm').textContent = next?.restore ? '已确认康复' : '变更已确认';
    drawFlow(graph);
  }
  function previewFlow() {
    draft = workspace.preview('flow', SellerDemo.flowId($('step').value, $('branch').value));
    renderFlow();
  }
  $('step').addEventListener('change', previewFlow);
  $('branch').addEventListener('change', previewFlow);
  $('flowRestore').addEventListener('click', () => {
    if (!workspace.settings().canRestoreFlow) return;
    draft = workspace.restore();
    renderFlow();
    $('flowCancel').focus();
  });
  function cancelFlow() {
    discard();
    renderFlow();
    $('step').focus();
  }
  $('flowCancel').addEventListener('click', cancelFlow);
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || event.isComposing || editor.open || draft?.field !== 'flow' ||
        $('message-node').hidden || $('flowPanel').hidden) return;
    event.preventDefault();
    cancelFlow();
  });
  $('flowConfirm').addEventListener('click', () => {
    const ok = draft?.field === 'flow' && workspace.confirm(draft);
    discard();
    renderFlow();
    if (!ok) $('flowVersion').textContent += ' · 草稿已过期，请重新选择。';
    $('step').focus();
  });

  for (const filters of document.querySelectorAll('.filters')) {
    for (const button of filters.children) {
      button.addEventListener('click', () => {
        for (const item of filters.children) item.setAttribute('aria-pressed', String(item === button));
        if (filters.parentElement.id === 'message-node') {
          discard();
          $('flowPanel').hidden = button !== filters.firstElementChild;
          if (!$('flowPanel').hidden) return renderFlow();
          flowEmpty.hidden = false;
          flowEmpty.querySelector('h2').textContent = button.textContent;
          flowEmpty.querySelector('p').textContent = '模拟对话历史';
        } else {
          const timezone = label('timezone', workspace.settings().values.timezone);
          $('ops-data').querySelector('p').textContent = button.textContent + ' · ' + timezone;
        }
      });
    }
  }
  function switchSeller() {
    scrub();
    workspace.select(seller.value);
    $('draftSeller').textContent = '';
    field.value = '';
    loadChoices();
    applySettings();
    render();
  }
  seller.addEventListener('change', switchSeller);
  $('fill').addEventListener('click', () => {
    scrub();
    $('appKey').value = 'demo-app';
    $('appSecret').value = 'demo-secret';
  });
  $('check').addEventListener('click', () => {
    const ok = workspace.check(...keys.map(input => input.value));
    scrub();
    render();
    $('notice').textContent = ok ? '模拟已确认·无外部连接' : '仅允许测试值。';
  });

  function ask(topic) {
    workspace.ask(topic);
    scrub();
    render();
    question.focus();
    if (topic === 'clarify') openDraft();
  }
  for (const button of document.querySelectorAll('[data-topic]')) {
    button.addEventListener('click', () => ask(button.dataset.topic));
  }
  $('reset').addEventListener('click', () => {
    workspace.clear();
    scrub();
    render();
    question.focus();
  });
  question.addEventListener('input', () => { $('send').disabled = !question.value.trim(); });
  $('send').addEventListener('click', () => ask(SellerDemo.intent(question.value)));
  question.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      $('send').click();
    }
  });
  window.addEventListener('pagehide', scrub);
  window.addEventListener('pageshow', event => {
    if (event.persisted) {
      switchSeller();
      navigate();
    }
  });
  switchSeller();
  navigate();
})();
