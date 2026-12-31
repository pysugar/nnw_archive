'use strict';

// This helper runs in an opaque sandbox. Feed-provided scripts remain blocked by CSP.
const parentOrigin = new URL(document.currentScript.src).origin;
window.addEventListener('message', event => {
  if (event.source !== parent || event.origin !== parentOrigin) return;
  if (event.data?.type === 'nnw-find') return findMatch(event.data.delta);
  if (event.data?.type !== 'nnw-reader-preferences') return;
  const {theme, fontSize, query} = event.data;
  if (query) highlight(query);
  if (['light', 'dark'].includes(theme)) document.documentElement.dataset.theme = theme;
  if (Number.isFinite(fontSize) && fontSize >= 15 && fontSize <= 23) {
    const ratio = scrollY / Math.max(1, document.documentElement.scrollHeight - innerHeight);
    document.documentElement.style.setProperty('--reader-size', `${fontSize}px`);
    window.scrollTo(0, ratio * Math.max(0, document.documentElement.scrollHeight - innerHeight));
  }
});

for (const image of document.querySelectorAll('.article-content img')) {
  let candidates;
  try { candidates = JSON.parse(image.dataset.imageCandidates || '[]'); }
  catch { candidates = []; }
  image.removeAttribute('data-image-candidates');
  let index = 0;
  let failed = false;
  const loadNext = () => {
    if (failed) return;
    index += 1;
    if (index < candidates.length) {
      image.src = candidates[index];
      return;
    }
    failed = true;
    image.hidden = true;
    const notice = document.createElement('div');
    notice.className = 'image-error';
    notice.textContent = '图片暂时无法加载，可前往原文查看。';
    if (candidates.length) {
      const link = document.createElement('a');
      link.href = candidates[0];
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      link.textContent = '打开图片';
      notice.append(link);
    }
    image.after(notice);
  };
  image.addEventListener('error', loadNext);
  if (!candidates.length || (image.complete && !image.naturalWidth)) loadNext();
}

let marked = '', selected = -1;
const matches = [];
function highlight(query) {
  if (query === marked) return;
  marked = query;
  const walker = document.createTreeWalker(document.querySelector('.article-content'), NodeFilter.SHOW_TEXT);
  const pattern = new RegExp(query, 'giu');
  while (walker.nextNode() && matches.length < 2000) {
    const node = walker.currentNode;
    for (const match of node.data.matchAll(pattern)) {
      const range = new Range();
      range.setStart(node, match.index);
      range.setEnd(node, match.index + match[0].length);
      matches.push(range);
      if (matches.length >= 2000) break;
    }
  }
  if (CSS.highlights) CSS.highlights.set('hits', new Highlight(...matches));
  if (matches.length) send('nnw-matches', {count: matches.length, current: 0});
}

function findMatch(delta) {
  if (!matches.length || ![1, -1].includes(delta)) return;
  selected = selected < 0 ? (delta === 1 ? 0 : matches.length - 1) : (selected + delta + matches.length) % matches.length;
  const range = matches[selected];
  for (let details = range.startContainer.parentElement.closest('details'); details; details = details.parentElement.closest('details')) {
    details.open = true;
  }
  if (CSS.highlights) CSS.highlights.set('current', new Highlight(range));
  window.scrollBy(0, range.getBoundingClientRect().top - innerHeight * .28);
  send('nnw-matches', {count: matches.length, current: selected + 1});
}

function send(type, value) {
  parent.postMessage({type, value}, parentOrigin);
}

function reportProgress() {
  const height = document.documentElement.scrollHeight - innerHeight;
  send('nnw-progress', height > 0 ? Math.min(1, Math.max(0, scrollY / height)) : 0);
}
window.addEventListener('scroll', reportProgress, {passive: true});
window.addEventListener('resize', reportProgress);
new ResizeObserver(reportProgress).observe(document.body);
document.addEventListener('selectionchange', () => {
  send('nnw-selection', window.getSelection().toString().trim());
});
document.addEventListener('keydown', event => {
  if (event.altKey || event.metaKey || event.ctrlKey || event.isComposing) return;
  if (['j', 'k', 'n', 'N', '/', '?', 'Escape'].includes(event.key) && !document.fullscreenElement) {
    event.preventDefault();
    if (!event.repeat) send('nnw-key', event.key === 'n' && event.shiftKey ? 'N' : event.key);
  }
});
send('nnw-reader-ready');
