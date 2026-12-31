import {openCapture, toast} from './pkm.js';

const base = '/api/integrations/pkm/v1';
const notices = {
  not_connected: 'PKM 尚未连接一键收录。连接后可直接收录整篇，也可以使用以下手动方式。',
  vault_unavailable: 'PKM 无法使用当前笔记库。请在 PKM 中检查笔记库后重试。',
  article_changed: '归档文章已更新。请重新打开文章，确认内容后再收录。',
  not_found: '归档中已找不到这篇文章。可以手动保存当前页面的内容。',
  busy: '有一篇文章正在收录，请稍后重试。',
  conflict: 'PKM 中已有不同版本，请在 PKM 中核对。已有内容未被覆盖。',
  too_large: '整篇超过接收上限，未截短正文。可以改用 Markdown 导出。',
  declined: 'PKM 未接受这次收录。',
  unsupported: '当前 PKM 无法接收这篇文章，可以改用 Markdown 导出。',
  unconfirmed: '没有收到入库确认。请先在 PKM 中查看这篇文章，避免重复保存。',
};

export function bindCapture(state, openArticle) {
  // Only a CLI-enabled server renders this control. Older servers keep the socket contract.
  if (document.getElementById('capture-history')) {
    const button = document.getElementById('capture');
    let render;
    button.disabled = true;
    import('./capture-cli.js').then(({bindCliCapture}) => {
      render = bindCliCapture(state, openArticle);
      render();
    }).catch(() => {
      button.disabled = false;
      button.addEventListener('click', () => {
        if (state.article) openCapture(state.article, state.body, state.selection, '未能加载一键收录，请刷新页面。');
      });
    });
    return () => render?.();
  }
  bindSocketCapture(state);
}

function bindSocketCapture(state) {
  const button = document.getElementById('capture');
  const more = document.getElementById('capture-more');
  let connected = false;
  let currentCheck;

  function renderConnection(ready) {
    connected = ready;
    more.hidden = !ready;
    button.parentElement.classList.toggle('direct', ready);
    button.title = ready ? '一键收录整篇到 PKM，不启动翻译' : '收录到 PKM · 查看可用方式';
    button.setAttribute('aria-label', ready ? '一键收录整篇到 PKM' : '收录到 PKM');
    if (ready) button.removeAttribute('aria-haspopup');
    else button.setAttribute('aria-haspopup', 'dialog');
  }

  async function checkConnection() {
    currentCheck?.abort();
    const check = new AbortController();
    currentCheck = check;
    const timer = setTimeout(() => check.abort(), 2500);
    try {
      const response = await fetch(base, {cache: 'no-store', signal: check.signal});
      const info = response.ok && await response.json();
      if (check === currentCheck) renderConnection(info?.capture === 'nnw.capture.v1' && info.connected === true);
    } catch {
      if (check === currentCheck) renderConnection(false);
    } finally {
      clearTimeout(timer);
    }
  }

  function manual(message = '') {
    if (state.article && !document.querySelector('dialog[open]')) {
      openCapture(state.article, state.body, state.selection, message);
    }
  }

  async function collect(event) {
    const article = state.article;
    if (!event.isTrusted || !article || button.disabled) return;
    button.disabled = more.disabled = true;
    button.setAttribute('aria-busy', 'true');
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 15000);
    let message = notices.unconfirmed;
    try {
      if (!connected) await checkConnection();
      if (article !== state.article) return;
      if (!connected || !article.pkm_revision) return manual(notices.not_connected);
      toast('正在收录到 PKM…');
      const response = await fetch(base + '/capture', {
        method: 'POST', redirect: 'error', signal: controller.signal,
        headers: {'Content-Type': 'application/json', 'X-NNW-Capture': '1'},
        body: JSON.stringify({article_id: article.articleID, revision: article.pkm_revision}),
      });
      const receipt = await response.json();
      if (response.ok && receipt.contract === 'nnw.receipt.v1' && receipt.item_id &&
          ['created', 'duplicate'].includes(receipt.status) && ['note', 'bookmark', 'article'].includes(receipt.kind)) {
        const kind = {note: '笔记', bookmark: '收藏', article: '原文'}[receipt.kind];
        const label = receipt.status === 'duplicate' ? 'PKM 已有这篇文章，未重复收录' : '已收录到 PKM · ' + kind;
        toast(state.article === article ? label : label + ' · ' + (article.title || '无标题文章').slice(0, 36));
        return;
      }
      if (Object.hasOwn(notices, receipt.error)) message = notices[receipt.error];
      if (receipt.error === 'not_connected') renderConnection(false);
    } catch { /* A lost response must never trigger an automatic second write. */ }
    finally {
      clearTimeout(timer);
      button.disabled = more.disabled = false;
      button.removeAttribute('aria-busy');
    }
    if (article === state.article && !document.querySelector('dialog[open]')) manual(message);
    else toast(message);
  }

  button.addEventListener('click', collect);
  more.addEventListener('click', () => manual());
  window.addEventListener('focus', checkConnection);
  renderConnection(false);
  checkConnection();
}
