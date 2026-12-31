import {openCapture, toast} from './pkm.js';

const $ = id => document.getElementById(id);
const base = '/api/integrations/pkm/v1';
const pendingKey = 'nnw-pkm-pending-v1';
const active = job => ['sending', 'queued', 'fetching', 'archiving'].includes(job?.status);
const hexID = value => typeof value === 'string' && /^[a-f0-9]{32}$/.test(value);

const errors = {
  cli_unavailable: '找不到可执行的 PKM CLI，请检查本机安装和命令路径。',
  cli_config: '请检查 PKM 的本机路径、收录通道和超时设置。',
  fallback_disabled: '无法区分原站与本机故障，未改用归档。请核对 PKM CLI 和知识库。',
  vault_unavailable: 'PKM 无法使用当前知识库，请检查 Vault 和状态目录。',
  privacy_blocked: 'PKM「仅本机」设置已阻止联网，未改用归档正文。',
  storage_error: 'PKM 读写失败，请检查磁盘空间和权限。',
  conflict: 'PKM 原文版本冲突或校验失败，请在 PKM 核对。',
  invalid_url: '未找到可用的公开原文链接，请检查文章地址。',
  invalid_request: 'PKM 未接受收录参数，请检查 CLI 版本和文章内容。',
  unsupported_contract: '请使用支持原文收录的 PKM CLI 0.1.1 或更高版本。',
  too_large: '归档正文超过 4 MiB，未截短或写入。',
  busy: '收录队列已满，请稍后重试。',
  archive_unavailable: '无法读取本机归档，请检查归档文件。',
  article_changed: '归档文章已更新，请重新打开并确认内容。',
  not_found: '归档中找不到这篇文章。',
  review_required: '这次手动确认已失效，请重新核对收录结果。',
  forbidden: '请在本机阅读器中操作。',
  internal_error: 'PKM 执行出错，请检查本机安装。',
};

function message(job) {
  switch (job.status) {
    case 'sending': return '正在提交收录请求…';
    case 'queued': return '已加入收录队列，等待 PKM 处理…';
    case 'fetching': return '正在获取原站正文和配图…';
    case 'archiving': return job.mode === 'fallback' ? '原站获取失败，正在收录归档正文…' : '正在收录归档内容…';
    case 'saved': {
      const images = job.images ? ` · ${job.images} 张本地配图` : '';
      const missing = job.missing_images ? ` · ${job.missing_images} 张配图未保存` : '';
      if (job.mode === 'url') return (job.duplicate ? 'PKM 已有这篇原文' : '已收录到 PKM') + images + missing;
      if (job.duplicate) return job.mode === 'fallback' ? '原站获取失败，PKM 已有这份归档正文' : 'PKM 已有这份归档内容，未重复收录';
      if (job.mode === 'manual') return '已收录归档内容，标题已标注完整性未确认';
      return job.mode === 'fallback' ? '原站获取失败，已收录归档正文' : '无原文链接，已收录归档正文';
    }
    case 'unconfirmed': {
      const detail = {timeout: '等待超时', interrupted: '进程中断', lost: '服务重启或记录已失效',
        connection: '暂时无法查询进度'}[job.error] || '没有收到可信回执，请检查 CLI 版本';
      return `收录结果未确认（${detail}）。请先在 PKM 中核对。`;
    }
    default: {
      if (['capture_failed', 'no_url'].includes(job.error)) {
        const reason = job.error === 'no_url' ? '无原文链接' : '原站获取失败';
        const details = {empty: '归档没有可用正文', summary: '归档仅有摘要',
          partial: '归档为节选或受限内容，未收录', uncertain: '无法确认归档正文是否完整'};
        return reason + '，' + (details[job.quality] || '未收录');
      }
      return '收录失败 · ' + (errors[job.error] || '请检查 PKM CLI 安装和设置。');
    }
  }
}

function tone(job) {
  if (active(job)) return 'running';
  if (job.status === 'saved') return job.missing_images ? 'warning' : 'saved';
  return job.status === 'review' ? 'warning' : 'error';
}

// These deadlines apply only to the local enqueue and status requests. Never resubmit a POST.
async function request(path, body) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 8000);
  try {
    const response = await fetch(base + path, {
      cache: 'no-store', redirect: 'error', signal: controller.signal,
      ...(body ? {method: 'POST', body: JSON.stringify(body),
        headers: {'Content-Type': 'application/json', 'X-NNW-Capture': '1'}} : {}),
    });
    return {status: response.status, data: await response.json()};
  } finally {
    clearTimeout(timer);
  }
}

function valid(job) {
  if (!hexID(job?.job_id) || typeof job.article_id !== 'string' || typeof job.title !== 'string' ||
      typeof job.revision !== 'string' || !/^[a-f0-9]{64}$/.test(job.revision)) return false;
  if (job.status === 'saved') return hexID(job.id) && hexID(job.version) && typeof job.duplicate === 'boolean';
  if (job.status === 'review') return job.quality === 'uncertain';
  return ['queued', 'fetching', 'archiving', 'failed', 'unconfirmed'].includes(job.status);
}

export function bindCliCapture(state, openArticle) {
  const button = $('capture');
  const more = $('capture-more');
  const log = $('capture-log');
  const records = new Map();
  const posting = new Set();
  const dismissed = new Set();
  let checking = 0;
  let timer;
  let offline = false;

  // Carry pending and unknown attempts through reloads without storing URLs, article bodies or success receipts.
  try {
    for (const task of JSON.parse(sessionStorage.getItem(pendingKey) || '[]')) {
      if (typeof task.title === 'string' && /^[a-f0-9]{64}$/.test(task.revision)) {
        const {revision, title, job_id, previous, error} = task;
        records.set(revision, {revision, title, job_id, previous, error, status: error ? 'unconfirmed' : 'queued'});
      }
    }
  } catch { /* The server still has the active jobs when session storage is disabled. */ }

  function savePending() {
    const pending = [...records.values()].filter(job => active(job) || job.status === 'unconfirmed')
      .map(({revision, job_id, previous, title, error}) => ({revision, job_id, previous, title, error}));
    try {
      if (pending.length) sessionStorage.setItem(pendingKey, JSON.stringify(pending));
      else sessionStorage.removeItem(pendingKey);
    } catch { /* Private browsing may disable storage. */ }
  }

  function remember(job) {
    const old = records.get(job.revision);
    if (!old || old.job_id !== job.job_id) records.delete(job.revision);
    records.set(job.revision, job);
    if (records.size > 40) {
      const oldest = [...records.values()].find(item => !active(item));
      if (oldest) records.delete(oldest.revision);
    }
    if (active(old) && !active(job) && job.revision !== state.article?.pkm_revision) {
      toast(`${message(job)} · ${job.title.slice(0, 42)}`);
    }
  }

  function label(job) {
    return offline && active(job) ? message({status: 'unconfirmed', error: 'connection'}) : message(job);
  }

  function renderList() {
    if (!log.open) return;
    const focused = document.activeElement?.dataset.revision;
    const items = [...records.values()].reverse().map(job => {
      const item = document.createElement('li');
      const title = document.createElement(job.article_id ? 'button' : 'strong');
      title.textContent = job.title;
      title.dataset.revision = job.revision;
      if (job.article_id) title.onclick = () => {
        log.close();
        dismissed.delete(job.job_id || job.revision);
        openArticle(job.article_id);
      };
      const result = document.createElement('span');
      result.textContent = label(job);
      item.dataset.tone = tone(job);
      item.append(title, result);
      return item;
    });
    $('capture-list').replaceChildren(...items);
    if (focused) [...log.querySelectorAll('button')].find(b => b.dataset.revision === focused)?.focus({preventScroll: true});
  }

  function render() {
    const job = records.get(state.article?.pkm_revision);
    const running = active(job);
    button.disabled = running;
    button.setAttribute('aria-busy', String(running));
    button.title = running ? label(job) : '由 PKM 获取原站正文和配图，不启动翻译';
    const feedback = $('capture-feedback');
    feedback.hidden = !job || dismissed.has(job.job_id || job.revision);
    if (!feedback.hidden) {
      feedback.dataset.tone = tone(job);
      const text = label(job);
      if ($('capture-message').textContent !== text) $('capture-message').textContent = text;
      $('capture-archive').hidden = job.status !== 'review';
      $('capture-dismiss').hidden = running;
    }
    const count = [...records.values()].filter(active).length;
    $('capture-history').hidden = !records.size;
    $('capture-count').textContent = count;
    $('capture-count').hidden = !count;
    renderList();
  }

  async function check() {
    clearTimeout(timer);
    const ticket = ++checking;
    try {
      const {status, data} = await request('/captures');
      if (ticket !== checking) return;
      if (status !== 200 || !Array.isArray(data.jobs) || !data.jobs.every(valid)) throw new Error();
      offline = false;
      const incoming = new Map(data.jobs.map(job => [job.revision, job]));
      for (const job of [...records.values()]) {
        if (posting.has(job.revision)) continue;
        const remote = incoming.get(job.revision);
        // A revision can have many attempts. A lost POST has no trusted job ID,
        // including when the first history response had not yet arrived.
        const pending = active(job) || job.status === 'unconfirmed';
        if (remote && (remote.job_id === job.previous || (pending && remote.job_id !== job.job_id))) {
          incoming.delete(job.revision);
        }
        if (active(job) && !incoming.has(job.revision)) {
          remember({...job, status: 'unconfirmed', error: 'lost'});
        } else if (job.status === 'review' && !remote) {
          remember({...job, status: 'failed', error: 'review_required'});
        }
      }
      for (const job of [...incoming.values()].reverse()) {
        if (!posting.has(job.revision)) remember(job);
      }
      savePending();
    } catch {
      if (ticket !== checking) return;
      offline = true;
    }
    render();
    if ([...records.values()].some(active)) {
      timer = setTimeout(check, offline || document.hidden ? 3500 : 850);
    }
  }

  async function submit(event, manual) {
    const article = state.article;
    const revision = article?.pkm_revision;
    const old = records.get(revision);
    if (!event.isTrusted || !revision || posting.has(revision) || active(old) || event.detail > 1) return;
    if (manual && old?.status !== 'review') return;
    if (old?.status === 'unconfirmed' && !window.confirm('上次收录结果未确认。已在 PKM 中核对，仍要重试吗？')) return;
    const body = {article_id: article.articleID, revision};
    const task = {...body, title: (article.title || '无标题文章').slice(0, 120), previous: old?.job_id || old?.previous, status: 'sending'};
    checking++;
    dismissed.delete(revision);
    posting.add(revision);
    remember(task);
    savePending();
    render();
    try {
      const {status, data} = await request(manual ? '/capture/archive' : '/capture', body);
      if (status === 202 && valid(data) && data.revision === revision && data.article_id === body.article_id) {
        remember(data);
      } else if (status >= 400 && data && Object.hasOwn(errors, data.error)) {
        remember({...task, status: 'failed', error: data.error});
      } else throw new Error();
    } catch {
      remember({...task, status: 'unconfirmed', error: 'unconfirmed'});
    } finally {
      posting.delete(revision);
      savePending();
      render();
      check();
    }
  }

  button.parentElement.classList.add('direct');
  button.removeAttribute('aria-haspopup');
  button.setAttribute('aria-label', '收录到 PKM');
  button.addEventListener('click', event => submit(event, false));
  more.hidden = false;
  more.addEventListener('click', () => {
    if (state.article) openCapture(state.article, state.body, state.selection);
  });
  $('capture-archive').addEventListener('click', event => submit(event, true));
  $('capture-dismiss').addEventListener('click', () => {
    const job = records.get(state.article?.pkm_revision);
    if (job) dismissed.add(job.job_id || job.revision);
    render();
    button.focus();
  });
  $('capture-history').addEventListener('click', () => {
    log.showModal();
    renderList();
    check();
  });
  window.addEventListener('focus', check);
  window.addEventListener('pageshow', event => { if (event.persisted) check(); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) check(); });
  check();
  return render;
}
