'use strict';
(() => {
  const byId = id => document.getElementById(id);
  const box = byId('message'), send = byId('send'), select = byId('thread');
  const fresh = byId('new'), read = byId('read'), sample = byId('sample');
  const log = byId('chat'), empty = byId('empty'), warning = byId('alert');
  const key = location.hash.slice(1);
  // Only keep drafts and their request receipts in this page's memory.
  const drafts = new Map(), attempts = new Map();
  let state = null, waiting = false, blocked = true;

  // iOS can resize only the visual viewport when the keyboard opens.
  const view = globalThis.visualViewport;
  if (view) {
    const fit = () => {
      const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 24;
      document.body.style.height = Math.floor(view.height) + 'px';
      document.body.style.top = Math.floor(view.offsetTop) + 'px';
      document.body.classList.toggle('compact', view.height < 510);
      document.body.classList.toggle('short', view.height < 350);
      if (atEnd) log.scrollTop = log.scrollHeight;
    };
    view.addEventListener('resize', fit);
    view.addEventListener('scroll', fit);
    fit();
  }
  function controls() {
    read.disabled = waiting || !key;
    select.disabled = fresh.disabled = waiting || blocked;
    box.disabled = blocked || Boolean(state?.pending);
    box.readOnly = waiting;
    sample.disabled = waiting || box.disabled || !!box.value.trim();
    send.disabled = waiting || box.disabled || !box.value.trim();
    send.textContent = waiting ? '稍候' : '发送';
  }
  function render(next) {
    const choices = next.threads.map(t => new Option(t.title || '新会话', t.id));
    const nodes = next.messages.map(m => {
      const row = document.createElement('article');
      const author = document.createElement('small'), body = document.createElement('p');
      row.className = m.role === 'user' ? 'user' : 'assistant';
      author.textContent = row.className === 'user' ? '我' : '本机模拟';
      body.textContent = m.content;
      row.append(author, body);
      return row;
    });
    if (state) {
      if (box.value) drafts.set(state.thread, box.value);
      else drafts.delete(state.thread);
    }
    // An interrupted request can still have committed. A matching title,
    // revision or message text alone is never a receipt for our draft.
    const attempt = attempts.get(next.thread);
    if (attempt && !next.pending && next.last_id === attempt.id) {
      if (drafts.get(next.thread) === attempt.draft) drafts.delete(next.thread);
      attempts.delete(next.thread);
    }
    state = next;
    select.replaceChildren(...choices);
    select.value = state.thread;
    box.value = drafts.get(state.thread) || '';
    log.replaceChildren(...nodes);
    log.hidden = !nodes.length;
    empty.hidden = !!nodes.length;
    sample.textContent = nodes.length ? '刚才的暗号是什么？' : '记住暗号：玫瑰星云';
    sample.hidden = Boolean(state.pending);
    warning.hidden = !state.pending;
    warning.textContent = state.pending ? '回复尚未确认，已暂停发送。请重新读取或新建会话。' : '';
    log.scrollTop = log.scrollHeight;
    blocked = false;
  }
  async function post(path, payload) {
    if (waiting || (blocked && path !== '/state')) return;
    const sending = path === '/send';
    if (sending) attempts.set(payload.thread, {id:payload.id, draft:box.value});
    waiting = true;
    controls();
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 10000);
    let status = 0;
    try {
      if (!key) throw new Error();
      const response = await fetch(path, {
        method:'POST', cache:'no-store', credentials:'omit', redirect:'error',
        signal:controller.signal,
        headers:{'Content-Type':'application/json','X-Host-Key':key},
        body:JSON.stringify(payload)
      });
      status = response.status;
      if (!response.ok) throw new Error();
      render(await response.json());
    } catch {
      blocked = true;
      if (state) select.value = state.thread;
      if (status === 403 || !key) {
        warning.textContent = '入口已失效，请用本机提供的完整地址重新打开。';
        log.replaceChildren();
        box.value = sample.textContent = '';
        drafts.clear();
        attempts.clear();
        state = null;
        log.hidden = sample.hidden = empty.hidden = true;
        select.replaceChildren(new Option('未连接', ''));
        select.value = '';
      } else if (status === 409) {
        warning.textContent = '会话已有变化，请点右上角重新读取后核对。';
      } else {
        warning.textContent = '未确认最新状态，请点右上角重新读取。消息不会自动重发。';
      }
      warning.hidden = false;
    } finally {
      clearTimeout(timer);
      waiting = false;
      controls();
      if (sending && !box.disabled) box.focus({preventScroll:true});
      else if ((blocked || state?.pending) && !read.disabled) read.focus({preventScroll:true});
      else if (path === '/new' && !box.disabled) box.focus({preventScroll:true});
      else if (path === '/select' && !select.disabled) select.focus({preventScroll:true});
    }
  }
  read.onclick = () => post('/state', {});
  fresh.onclick = () => post('/new', {id:crypto.randomUUID()});
  select.onchange = () => post('/select', {thread:select.value});
  sample.onclick = () => {
    if (sample.disabled) return;
    box.value = sample.textContent;
    controls();
    box.focus({preventScroll:true});
  };
  box.oninput = () => {
    if (state && !box.disabled && !waiting) attempts.delete(state.thread);
    controls();
  };
  box.onkeydown = e => {
    if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229 && !e.shiftKey && !e.repeat) {
      e.preventDefault();
      if (!send.disabled) send.form.requestSubmit();
    }
  };
  send.form.onsubmit = e => {
    e.preventDefault();
    if (!state || send.disabled) return;
    return post('/send', {thread:state.thread, id:crypto.randomUUID(), revision:state.revision, text:box.value.trim()});
  };
  post('/state', {});
})();
