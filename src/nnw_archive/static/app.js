import {articleBody, articleTitle, articleURL, escapeHTML, formatDate, readerDocument} from './article.js';
import {copyLink} from './pkm.js';
import {bindCapture} from './capture.js';

const $ = id => document.getElementById(id);
const icon = name => `<svg class="icon" aria-hidden="true"><use href="#i-${name}"/></svg>`;
const number = new Intl.NumberFormat('zh-CN').format;
const systemTheme = matchMedia('(prefers-color-scheme: dark)');
const narrow = matchMedia('(max-width: 760px)');
const statuses = ['unread', 'starred', 'retained'];
const fields = {q: 'q', feed: 'feed_id', folder: 'folder', 'date-from': 'from', 'date-to': 'to'};
const state = {
  page: 1, pages: 1, total: 0, items: [], feeds: [], stars: [], articleID: null, article: null,
  searchController: null, articleController: null, params: null, body: '', selection: '', pattern: '',
};
let frame = $('article-frame');

function preference(key, value) {
  try {
    if (value === undefined) return localStorage.getItem(`nnw-${key}`);
    localStorage.setItem(`nnw-${key}`, value);
  } catch { /* Preferences are optional. */ }
  return null;
}

const savedSize = Number(preference('font-size'));
let fontSize = savedSize >= 15 && savedSize <= 23 ? savedSize : 17;
let themeChoice = preference('theme');
if (!['light', 'dark'].includes(themeChoice)) themeChoice = null;

async function fetchJSON(url, signal) {
  const response = await fetch(url, {signal, headers: {Accept: 'application/json'}});
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
  return payload;
}

function pressed(name) {
  return $(name).getAttribute('aria-pressed') === 'true';
}

function togglePanel(expanded) {
  $('filter-panel').hidden = !expanded;
  $('filter-toggle').setAttribute('aria-expanded', String(expanded));
  $('filter-toggle').setAttribute('aria-label', expanded ? '收起筛选' : '展开筛选');
  updateFilters();
}

function updateFilters() {
  const active = statuses.some(pressed);
  $('all').setAttribute('aria-pressed', String(!active));
  const titles = {
    folder: $('folder').selectedOptions[0]?.text,
    feed: $('feed').selectedOptions[0]?.text,
    'date-from': '从 ' + $('date-from').value,
    'date-to': '至 ' + $('date-to').value,
    'title-only': '只搜索标题',
  };
  const chips = $('chips');
  chips.replaceChildren();
  for (const [id, title] of Object.entries(titles)) {
    if (!(id === 'title-only' ? $(id).checked : $(id).value)) continue;
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.innerHTML = `<span>${escapeHTML(title)}</span>${icon('close')}`;
    chip.setAttribute('aria-label', `移除筛选 ${title}`);
    chip.addEventListener('click', () => {
      if (id === 'title-only') $(id).checked = false;
      else $(id).value = '';
      if (id === 'folder') populateFeeds();
      search();
    });
    chips.append(chip);
  }
  const count = chips.childElementCount;
  chips.hidden = !count || !$('filter-panel').hidden;
  $('filter-count').textContent = count;
  $('filter-count').hidden = !count;
  $('filter-toggle').classList.toggle('has-filters', count > 0);
  $('reset').hidden = !(count || active || $('q').value.trim());
  $('q').placeholder = $('title-only').checked ? '搜索文章标题…' : '搜索标题与正文…';
  $('q').setAttribute('aria-label', $('title-only').checked ? '搜索文章标题' : '搜索标题与正文');
}

function paramsFor(page) {
  const params = new URLSearchParams({page, page_size: $('page-size').value});
  for (const [id, key] of Object.entries(fields)) {
    if ($(id).value.trim()) params.set(key, $(id).value.trim());
  }
  for (const name of statuses) if (pressed(name)) params.set(name, '1');
  if ($('title-only').checked) params.set('title_only', '1');
  if ($('order').value === 'oldest') params.set('order', 'oldest');
  return params;
}

function setLocation(mode) {
  const params = new URLSearchParams(state.params);
  if (params.get('page') === '1') params.delete('page');
  if (params.get('page_size') === '50') params.delete('page_size');
  if (state.articleID) params.set('article', state.articleID);
  const href = location.pathname + (params.size ? '#' + params : '');
  if (href !== location.pathname + location.hash) history[mode + 'State'](null, '', href);
}

function setOption(id, value) {
  if (value && !Array.from($(id).options).some(option => option.value === value)) {
    $(id).append(new Option(value, value));
  }
  $(id).value = value || '';
}

function restore() {
  const params = new URLSearchParams(location.hash.slice(1));
  $('pkm-dialog').close();
  for (const name of statuses) $(name).setAttribute('aria-pressed', String(params.get(name) === '1'));
  for (const [id, key] of Object.entries(fields)) {
    if (!['folder', 'feed'].includes(id)) $(id).value = params.get(key) || '';
  }
  setOption('folder', params.get('folder'));
  populateFeeds();
  setOption('feed', params.get('feed_id'));
  $('title-only').checked = params.has('title_only');
  $('order').value = params.get('order') === 'oldest' ? 'oldest' : 'newest';
  const size = params.get('page_size') || (location.hash ? '50' : preference('page-size'));
  $('page-size').value = ['25', '50', '100', '200'].includes(size) ? size : '50';
  const page = Math.min(100000, Math.max(1, parseInt(params.get('page'), 10) || 1));
  const id = params.get('article');
  if (state.params?.toString() === paramsFor(page).toString() && (!id || state.items.some(item => item.articleID === id)) &&
      $('results').getAttribute('aria-busy') === 'false') {
    updateFilters();
    if (id) loadArticle(id, 'replace', true);
    else closeReader();
  } else search(page, {id, mode: 'replace'});
}

function resetFilters(stars = false, id = null) {
  for (const key of Object.keys(fields)) $(key).value = '';
  for (const name of statuses) $(name).setAttribute('aria-pressed', String(stars && name === 'starred'));
  $('title-only').checked = false;
  $('order').value = 'newest';
  populateFeeds();
  search(1, {id});
}

function populateFeeds() {
  const selected = $('feed').value;
  $('feed').replaceChildren(new Option('全部订阅源', ''));
  for (const feed of state.feeds) {
    if ($('folder').value && feed.folder_path !== $('folder').value) continue;
    $('feed').append(new Option(`${feed.display_name || feed.feedID} · ${number(feed.article_count)}`, feed.feedID));
  }
  if (Array.from($('feed').options).some(option => option.value === selected)) $('feed').value = selected;
}

async function loadFeeds() {
  try {
    state.feeds = await fetchJSON('/api/feeds');
    const folder = $('folder').value, feed = $('feed').value;
    const folders = [...new Set(state.feeds.map(item => item.folder_path).filter(Boolean))].sort((a, b) => a.localeCompare(b));
    $('folder').replaceChildren(new Option('全部文件夹', ''));
    for (const name of folders) $('folder').append(new Option(name, name));
    setOption('folder', folder);
    populateFeeds();
    setOption('feed', feed);
    updateFilters();
  } catch {
    $('app-notice').textContent = '订阅源列表暂时无法读取，仍可使用关键词搜索。刷新页面可重试。';
    $('app-notice').hidden = false;
  }
}

async function loadStats() {
  try {
    const data = await fetchJSON('/api/stats');
    const last = data.last_run;
    const time = last?.finished_at ? new Date(last.finished_at).toLocaleString('zh-CN', {month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'}) : '';
    const sync = last?.error ? '最近同步失败' : time ? '最近同步 ' + time : last ? '正在同步' : '尚未同步';
    $('stats').innerHTML = `<span><strong>${number(data.articles)}</strong>篇文章</span><span><strong>${number(data.feeds)}</strong>个订阅源</span><span title="原始库已移除，归档中仍然保留"><strong>${number(data.source_deleted)}</strong>篇历史保留</span><span class="sync-status${last?.error ? ' warning' : ''}">${escapeHTML(sync)}</span>`;
    $('starred').title = `归档中有 ${number(data.starred)} 篇星标文章`;
    $('unread').title = `归档中有 ${number(data.unread)} 篇未读文章`;
    if (data.starred) loadStars();
  } catch { $('stats').textContent = '统计暂不可用'; }
}

function marked(text, pattern) {
  if (!pattern) return escapeHTML(text);
  const parts = text.split(new RegExp(`(${pattern})`, 'giu'));
  return parts.map((part, i) => i % 2 ? `<mark>${escapeHTML(part)}</mark>` : escapeHTML(part)).join('');
}

function itemButton(item, overview = false) {
  const button = document.createElement('button');
  button.type = 'button';
  button.title = articleTitle(item);
  const feed = item.feedTitle || item.feedID || '未知订阅源';
  const pattern = overview ? '' : state.pattern;
  button.className = overview ? 'highlight' : 'item' + (!item.read ? ' unread' : '');
  button.dataset.articleId = item.articleID;
  button.innerHTML = `
    <span class="item-topline">
      ${overview ? '' : `<span class="feed-monogram" aria-hidden="true">${escapeHTML(Array.from(feed)[0])}</span>`}
      <span class="item-feed">${escapeHTML(feed)}</span>
      ${!item.read && !overview ? '<span class="unread-dot" role="img" aria-label="未读"></span>' : ''}
      ${item.starred ? `<span class="star-icon" role="img" aria-label="星标">${icon('star')}</span>` : ''}
      ${item.source_deleted_at ? `<span role="img" aria-label="历史保留" title="历史保留">${icon('archive')}</span>` : ''}
      <span class="item-time">${escapeHTML(formatDate(item.datePublished ?? item.dateArrived))}</span>
    </span>
    <span class="item-title">${marked(articleTitle(item), pattern)}</span>
    ${item.excerpt ? `<span class="item-excerpt">${marked(item.excerpt, pattern)}</span>` : ''}`;
  button.addEventListener('click', () => {
    if (overview) resetFilters(true, item.articleID);
    else loadArticle(item.articleID);
  });
  return button;
}

async function loadStars() {
  try {
    const payload = await fetchJSON('/api/search?starred=1&page_size=10');
    state.stars = payload.items.slice(0, 4);
    $('highlights').replaceChildren(...state.stars.map(item => itemButton(item, true)));
    showOverview();
  } catch { /* A failed optional preview must not interrupt the list. */ }
}

function showOverview() {
  if (state.articleID || !state.params || !state.items.length) return;
  const show = state.params.size === 2 && state.page === 1 && state.stars.length > 0;
  $('overview').hidden = !show;
  $('reader-state').hidden = show;
}

function renderListState(title, description, retry = null) {
  const panel = document.createElement('div');
  panel.className = `list-state${retry ? ' error' : ''}`;
  panel.innerHTML = `<strong>${escapeHTML(title)}</strong><div>${escapeHTML(description)}</div>`;
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'primary-button';
  button.textContent = retry ? '重试' : '清除筛选';
  button.addEventListener('click', retry || (() => resetFilters()));
  if (retry || !$('reset').hidden) panel.append(button);
  $('results').replaceChildren(panel);
}

function renderResults(payload) {
  Object.assign(state, {page: payload.page, pages: payload.pages, items: payload.items, total: payload.total});
  state.params.set('page', state.page);
  $('page-number').value = state.page;
  $('page-number').disabled = state.pages === 1;
  $('page-total').textContent = `/ ${state.pages}`;
  $('result-count').textContent = `${number(payload.total)} 篇文章`;
  $('prev').disabled = state.page <= 1;
  $('next').disabled = state.page >= state.pages;
  if (!state.items.length) {
    renderListState('这里还没有文章', $('reset').hidden ? '同步后，归档中的文章会显示在这里。' : '试试其他关键词，或调整订阅源和日期范围。');
    if ($('reset').hidden) showReaderState('归档中还没有文章', '完成首次同步后刷新此页。');
    else showReaderState('没有匹配的文章', '请检查左侧的搜索词和筛选条件。');
    return;
  }
  $('results').replaceChildren(...state.items.map(item => itemButton(item)));
  $('results').scrollTop = 0;
  showOverview();
}

async function search(page = 1, {id, edge, mode = 'push'} = {}) {
  updateFilters();
  const invalid = $('date-from').value && $('date-to').value && $('date-from').value > $('date-to').value;
  $('date-hint').textContent = invalid ? '开始日期不能晚于结束日期。' : '文章日期按 UTC 显示，包含结束日。';
  $('date-hint').classList.toggle('error', !!invalid);
  if (invalid) {
    togglePanel(true);
    $('date-hint').scrollIntoView({block: 'nearest'});
    return;
  }
  state.searchController?.abort();
  const controller = new AbortController();
  state.searchController = controller;
  state.page = page;
  state.params = paramsFor(page);
  state.pattern = $('q').value.trim().split(/\s+/).map(word => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|');
  state.items = [];
  closeReader();
  $('results').innerHTML = '<div class="skeleton" aria-hidden="true"><span></span><span></span><span></span></div>'.repeat(6);
  $('results').setAttribute('aria-busy', 'true');
  $('result-count').textContent = '正在查找文章…';
  $('prev').disabled = $('next').disabled = $('page-number').disabled = true;
  try {
    const request = new URLSearchParams(state.params);
    if (id) request.set('locate', id);
    const payload = await fetchJSON(`/api/search?${request}`, controller.signal);
    if (controller !== state.searchController) return;
    renderResults(payload);
    const target = edge ? state.items.at(edge === 'first' ? 0 : -1)?.articleID : id;
    if (target) loadArticle(target, mode, true);
    else setLocation(mode);
  } catch (error) {
    if (controller !== state.searchController || error.name === 'AbortError') return;
    $('result-count').textContent = '加载失败';
    $('page-number').value = '—';
    $('page-total').textContent = '/ —';
    renderListState('暂时无法加载文章', `请检查筛选条件或本地服务。${error.message}`, () => search(page, {id, edge, mode}));
  } finally {
    if (controller === state.searchController) $('results').setAttribute('aria-busy', 'false');
  }
}

function showReaderState(title, description, retry = false) {
  updateCapture?.();
  // Discard the old context, including any playing media and in-flight images.
  if (frame.hasAttribute('srcdoc')) {
    const blank = frame.cloneNode(false);
    blank.removeAttribute('srcdoc');
    blank.hidden = true;
    frame.replaceWith(blank);
    frame = blank;
  }
  $('reader-actions').hidden = $('reader-nav').hidden = $('overview').hidden = $('match-next').hidden = true;
  $('original').hidden = true;
  $('original').removeAttribute('href');
  $('reader-state').hidden = false;
  $('state-title').textContent = title;
  $('state-description').textContent = description;
  $('retry-article').hidden = !retry;
  $('progress').style.transform = 'scaleX(0)';
  $('reader-stage').setAttribute('aria-busy', String(!!state.articleID && !retry));
  document.title = '阅读归档 · NetNewsWire';
}

function closeReader() {
  state.articleController?.abort();
  state.articleController = null;
  state.articleID = state.article = null;
  state.selection = state.body = '';
  $('workspace').classList.remove('reading');
  $('reader-source').textContent = '阅读空间';
  const active = $('results').querySelector('.item.active');
  active?.classList.remove('active');
  active?.removeAttribute('aria-current');
  showReaderState('选择一篇文章', '从左侧列表打开文章，或按 J 开始阅读。');
  showOverview();
}

function updateReaderPreferences() {
  if (!state.article) return;
  frame.contentWindow?.postMessage({
    type: 'nnw-reader-preferences', theme: document.documentElement.dataset.theme, fontSize,
    query: state.params.has('title_only') ? '' : state.pattern,
  }, '*');
  $('font-smaller').disabled = fontSize <= 15;
  $('font-larger').disabled = fontSize >= 23;
}

function articlePosition() {
  return state.items.findIndex(item => item.articleID === state.articleID);
}

function updateNavigation() {
  const index = articlePosition();
  $('reader-nav').hidden = index < 0;
  if (index < 0) return;
  const rank = (state.page - 1) * Number(state.params.get('page_size')) + index + 1;
  $('article-index').textContent = `${number(rank)} / ${number(state.total)}`;
  $('previous-article').disabled = rank === 1;
  $('next-article').disabled = rank >= state.total;
}

async function loadArticle(id, mode = state.articleID ? 'replace' : 'push', reveal = false) {
  state.articleController?.abort();
  const controller = new AbortController();
  state.articleController = controller;
  state.articleID = id;
  state.article = null;
  state.selection = state.body = '';
  setLocation(mode);
  for (const button of $('results').querySelectorAll('.item')) {
    const selected = button.dataset.articleId === id;
    button.classList.toggle('active', selected);
    if (selected) {
      button.setAttribute('aria-current', 'true');
      if (reveal) {
        button.scrollIntoView({block: 'nearest'});
        if (!narrow.matches && document.activeElement.closest('.item')) button.focus({preventScroll: true});
      }
    } else button.removeAttribute('aria-current');
  }
  $('workspace').classList.add('reading');
  $('reader-source').textContent = '正在打开文章…';
  showReaderState('正在打开文章', '正在读取归档中的正文…');
  if (narrow.matches) $('back').focus({preventScroll: true});
  try {
    const article = await fetchJSON(`/api/articles/${encodeURIComponent(id)}`, controller.signal);
    if (controller !== state.articleController) return;
    const body = articleBody(article);
    // Replace the browsing context so the next article starts at the top on WebKit too.
    const nextFrame = frame.cloneNode(false);
    nextFrame.srcdoc = readerDocument(article, body, fontSize);
    nextFrame.hidden = false;
    frame.replaceWith(nextFrame);
    frame = nextFrame;
    state.article = article;
    updateCapture?.();
    state.body = body;
    document.title = articleTitle(article) + ' · NetNewsWire';
    $('reader-source').textContent = article.feedTitle || article.feedID || '阅读空间';
    const url = articleURL(article);
    $('original').hidden = !url;
    if (url) $('original').href = url;
    $('reader-actions').hidden = false;
    $('reader-state').hidden = true;
    $('reader-stage').setAttribute('aria-busy', 'false');
    updateNavigation();
    updateReaderPreferences();
  } catch (error) {
    if (controller !== state.articleController || error.name === 'AbortError') return;
    $('reader-source').textContent = '文章加载失败';
    showReaderState('这篇文章暂时无法打开', `可以重试，或从列表选择另一篇文章。\n${error.message}`, true);
  }
}

function stepArticle(delta) {
  if (!state.items.length) return;
  const index = articlePosition();
  const target = index < 0 ? (delta > 0 ? 0 : state.items.length - 1) : index + delta;
  if (state.items[target]) loadArticle(state.items[target].articleID, undefined, true);
  else if (state.page + delta > 0 && state.page + delta <= state.pages) {
    search(state.page + delta, {edge: delta > 0 ? 'first' : 'last', mode: 'replace'});
  }
}

function backToList() {
  if (!state.articleID) return;
  const active = $('results').querySelector('.item.active');
  closeReader();
  setLocation('replace');
  active?.focus({preventScroll: true});
}

function shortcut(key) {
  if (document.querySelector('dialog[open]')) return;
  if (key === 'Escape') backToList();
  else if (key === '/') {
    if (narrow.matches) backToList();
    $('q').focus();
    $('q').select();
  } else if (key === 'j' || key === 'k') stepArticle(key === 'j' ? 1 : -1);
  else if ((key === 'n' || key === 'N') && !$('match-next').hidden) {
    frame.contentWindow.postMessage({type: 'nnw-find', delta: key === 'n' ? 1 : -1}, '*');
  }
  else if (key === '?') $('shortcuts').showModal();
}

window.addEventListener('message', event => {
  if (!state.article || event.source !== frame.contentWindow || event.origin !== 'null') return;
  const {type, value} = event.data || {};
  if (type === 'nnw-reader-ready') updateReaderPreferences();
  if (type === 'nnw-progress' && Number.isFinite(value)) $('progress').style.transform = `scaleX(${value})`;
  if (type === 'nnw-selection' && typeof value === 'string') state.selection = value;
  if (type === 'nnw-matches' && value?.count > 0) {
    $('match-next').hidden = false;
    $('match-count').textContent = value.current ? `${value.current} / ${value.count}` : `${value.count} 处`;
  }
  if (type === 'nnw-key') shortcut(value);
});

function applyTheme() {
  const theme = themeChoice || (systemTheme.matches ? 'dark' : 'light');
  document.documentElement.dataset.theme = theme;
  const label = theme === 'dark' ? '切换浅色主题' : '切换深色主题';
  $('theme').setAttribute('aria-label', label);
  $('theme').title = label;
  $('theme').innerHTML = icon(theme === 'dark' ? 'sun' : 'moon');
  updateReaderPreferences();
}

function applyDensity(compact) {
  $('results').classList.toggle('compact', compact);
  const label = compact ? '显示摘要' : '隐藏摘要';
  $('density').setAttribute('aria-pressed', String(compact));
  $('density').setAttribute('aria-label', label);
  $('density').title = label;
  $('density').innerHTML = icon(compact ? 'rows' : 'dense');
  $('results').querySelector('.active')?.scrollIntoView({block: 'nearest'});
}

$('filters').addEventListener('submit', event => { event.preventDefault(); search(); });
for (const name of statuses) $(name).addEventListener('click', () => {
  $(name).setAttribute('aria-pressed', String(!pressed(name)));
  search();
});
$('all').addEventListener('click', () => {
  for (const name of statuses) $(name).setAttribute('aria-pressed', 'false');
  search();
});
for (const name of ['feed', 'date-from', 'date-to', 'order', 'title-only']) $(name).addEventListener('change', () => search());
$('page-size').addEventListener('change', () => { preference('page-size', $('page-size').value); search(); });
$('folder').addEventListener('change', () => { populateFeeds(); search(); });
$('q').addEventListener('input', event => {
  if (!event.isComposing && !$('q').value && state.params?.has('q')) search();
});
$('prev').addEventListener('click', () => search(state.page - 1));
$('next').addEventListener('click', () => search(state.page + 1));
$('page-number').addEventListener('focus', () => $('page-number').select());
$('page-form').addEventListener('submit', event => {
  event.preventDefault();
  const value = Number($('page-number').value);
  const page = Number.isInteger(value) && value > 0 ? Math.min(state.pages, value) : state.page;
  $('page-number').value = page;
  if (page !== state.page) search(page);
});
$('page-number').addEventListener('blur', () => { $('page-number').value = state.page; });
$('reset').addEventListener('click', () => resetFilters());
$('show-stars').addEventListener('click', () => resetFilters(true));
$('filter-toggle').addEventListener('click', () => togglePanel($('filter-panel').hidden));
$('density').addEventListener('click', () => {
  const compact = !pressed('density');
  preference('compact', compact);
  applyDensity(compact);
});
$('retry-article').addEventListener('click', () => { if (state.articleID) loadArticle(state.articleID); });
$('previous-article').addEventListener('click', () => stepArticle(-1));
$('next-article').addEventListener('click', () => stepArticle(1));
$('match-next').addEventListener('click', () => shortcut('n'));
$('back').addEventListener('click', backToList);
$('permalink').addEventListener('click', () => copyLink(state.articleID));
const updateCapture = bindCapture(state, id => {
  if (state.items.some(item => item.articleID === id)) loadArticle(id, 'push', true);
  else resetFilters(false, id);
});
$('help').addEventListener('click', () => $('shortcuts').showModal());
document.addEventListener('keydown', event => {
  if (event.ctrlKey || event.metaKey || event.altKey || event.isComposing || event.defaultPrevented ||
      ['INPUT', 'SELECT', 'TEXTAREA'].includes(event.target.tagName) || document.querySelector('dialog[open]')) return;
  if (['j', 'k', 'n', 'N', '/', '?', 'Escape'].includes(event.key)) {
    event.preventDefault();
    if (!event.repeat) shortcut(event.key === 'n' && event.shiftKey ? 'N' : event.key);
  }
});
$('theme').addEventListener('click', () => {
  themeChoice = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  preference('theme', themeChoice);
  applyTheme();
});
systemTheme.addEventListener('change', () => { if (!themeChoice) applyTheme(); });
for (const [name, delta] of [['font-smaller', -1], ['font-larger', 1]]) $(name).addEventListener('click', () => {
  fontSize = Math.max(15, Math.min(23, fontSize + delta));
  preference('font-size', fontSize);
  updateReaderPreferences();
});
window.addEventListener('popstate', restore);
applyTheme();
applyDensity(preference('compact') === 'true');
restore();
loadStats();
loadFeeds();
