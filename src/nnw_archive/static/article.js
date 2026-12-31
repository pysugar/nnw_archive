// The same sanitized document supplies the reader and the PKM export.
const dateFormat = new Intl.DateTimeFormat('zh-CN', {year: 'numeric', month: '2-digit', day: '2-digit', timeZone: 'UTC'});

function escapeHTML(value) {
  return String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[char]));
}

function formatDate(value) {
  if (value === null || value === undefined || value === '') return '日期未知';
  const date = new Date(Number.isFinite(Number(value)) ? Number(value) * 1000 : value);
  return Number.isNaN(date.getTime()) ? '日期未知' : dateFormat.format(date);
}

function safeURL(value, base, protocols = ['http:', 'https:']) {
  if (!value) return null;
  try {
    const url = base ? new URL(value, base) : new URL(value);
    return protocols.includes(url.protocol) && !url.username && !url.password ? url.href : null;
  } catch { return null; }
}

function articleURL(article) {
  return safeURL(article.url) || safeURL(article.externalURL);
}

function articleTitle(article) {
  return article.title?.trim() || '无标题文章';
}

function byline(article) {
  return (article.authors || []).map(author => author.name).filter(Boolean).join('、');
}

function attachments(article) {
  let data;
  try { data = JSON.parse(article.attachments || '[]'); }
  catch { return []; }
  if (!Array.isArray(data)) return [];
  return data.flatMap(item => {
    const url = safeURL(item?.url, articleURL(article));
    if (!url) return [];
    const type = typeof item.mimeType === 'string' ? item.mimeType.split(';')[0] : '';
    const name = String(item.title || new URL(url).pathname.split('/').pop() || '打开附件');
    const size = Number(item.sizeInBytes);
    const sizeText = size > 0 && Number.isFinite(size) ? (size < 1048576 ? Math.ceil(size / 1024) + ' KB' : (size / 1048576).toFixed(1) + ' MB') : '';
    return [{url, name, details: [type, sizeText].filter(Boolean).join(' · ')}];
  });
}

function attachmentList(article) {
  const links = attachments(article).map(({url, name, details}) =>
    '<a target="_blank" rel="noopener noreferrer" href="' + escapeHTML(url) + '">' +
    escapeHTML(name) + ' ↗<small>' + escapeHTML(details) + '</small></a>');
  return links.length ? '<section class="attachments"><h2>文章附件</h2>' + links.join('') + '</section>' : '';
}

function imageURL(value, base) {
  return safeURL(value, base) || (/^data:image\/(png|jpeg|gif|webp);base64,[a-z\d+/=\s]+$/i.test(value || '') ? value : null);
}

function srcsetURLs(value) {
  if (!value) return [];
  // Commas inside CDN URLs are legal; split at the descriptor, not at every comma.
  const entries = [...value.matchAll(/(?:^|,)\s*(\S+?)\s+(\d+(?:\.\d+)?[wx])(?=\s*,|\s*$)/g)];
  return entries.length ? entries.reverse().map(entry => entry[1]) : [value.trim()];
}

function imageCandidates(element, base) {
  const src = element.getAttribute('src');
  const lazy = ['data-src', 'data-original', 'data-lazy-src', 'data-original-src'].map(name => element.getAttribute(name));
  const responsive = ['srcset', 'data-srcset'].flatMap(name => srcsetURLs(element.getAttribute(name)));
  for (const source of element.closest('picture')?.querySelectorAll('source') || []) {
    responsive.push(...srcsetURLs(source.getAttribute('srcset') || source.getAttribute('data-srcset')));
  }
  const candidates = [element.getAttribute('data-canonical-src')];
  if (src?.startsWith('data:')) candidates.push(...lazy, ...responsive, src);
  else candidates.push(src, ...lazy, ...responsive);
  return [...new Set(candidates.map(value => imageURL(value, base)).filter(Boolean))].slice(0, 8);
}

// Feed markup is untrusted. Only the nonce-protected reader helper may run scripts.
function articleBody(article) {
  const markup = article.contentHTML?.trim().replace(/^<!\[CDATA\[([\s\S]*)\]\]>$/, '$1').trim();
  if (!markup) {
    const text = article.contentText || article.markdown || article.summary;
    return text ? `<div class="plain-text">${escapeHTML(text)}</div>` : '<p class="content-empty">归档中没有保存正文。</p>';
  }
  const doc = new DOMParser().parseFromString(markup, 'text/html');
  const allowed = new Set('a abbr b blockquote br caption code col colgroup dd del details div dl dt em figcaption figure h1 h2 h3 h4 h5 h6 hr i img li mark ol p picture pre s section small source span strong sub summary sup table tbody td th thead tfoot time tr u ul video audio'.split(' '));
  const drop = new Set('script style iframe frame frameset object embed form input button textarea select option link meta base noscript svg math template'.split(' '));
  const base = articleURL(article) || safeURL(article.feedURL);
  const images = new Map([...doc.body.querySelectorAll('img')].map(element => [element, imageCandidates(element, base)]));
  for (const element of [...doc.body.querySelectorAll('*')]) {
    const tag = element.localName;
    if (drop.has(tag)) { element.remove(); continue; }
    if (!allowed.has(tag)) { element.replaceWith(...element.childNodes); continue; }
    for (const attribute of [...element.attributes]) {
      const name = attribute.name;
      const value = attribute.value;
      element.removeAttribute(name);
      if (['alt', 'title', 'lang', 'datetime', 'id'].includes(name)) element.setAttribute(name, value);
      if (name === 'dir' && ['rtl', 'ltr', 'auto'].includes(value)) element.setAttribute(name, value);
      if (['colspan', 'rowspan', 'start'].includes(name) && /^\d{1,3}$/.test(value)) element.setAttribute(name, value);
      if (tag === 'a' && name === 'href') {
        const url = safeURL(value, base, ['http:', 'https:', 'mailto:']);
        if (url) element.setAttribute('href', url);
      }
      if (['source', 'video', 'audio'].includes(tag) && name === 'src') {
        const url = safeURL(value, base);
        if (url) element.setAttribute('src', url);
      }
    }
    if (tag === 'a') { element.setAttribute('target', '_blank'); element.setAttribute('rel', 'noopener noreferrer'); }
    if (tag === 'img') {
      const candidates = images.get(element);
      if (candidates.length) element.setAttribute('src', candidates[0]);
      element.setAttribute('data-image-candidates', JSON.stringify(candidates));
      element.setAttribute('loading', 'lazy');
      element.setAttribute('referrerpolicy', 'no-referrer');
    }
    if (['video', 'audio'].includes(tag)) { element.setAttribute('controls', ''); element.setAttribute('preload', 'none'); }
  }
  if (!doc.body.textContent.trim() && !doc.body.querySelector('img,video,audio')) {
    return articleBody({...article, contentHTML: null});
  }
  return doc.body.innerHTML;
}

function readerDocument(article, body, fontSize) {
  const dark = document.documentElement.dataset.theme === 'dark';
  const [bg, ink, muted, line, accent, soft] = ['bg', 'ink', 'muted', 'line', 'accent', 'soft'].map(name => `var(--${name})`);
  const nonce = [...crypto.getRandomValues(new Uint8Array(18))].map(value => value.toString(16).padStart(2, '0')).join('');
  const helperURL = new URL('/static/reader.js', window.location.href).href;
  const authors = byline(article);
  const metadata = [formatDate(article.datePublished ?? article.dateArrived), authors, article.starred ? '已加星标' : null].filter(Boolean);
  return `<!doctype html><html lang="zh-CN" data-theme="${dark ? 'dark' : 'light'}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="referrer" content="no-referrer"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${nonce}'; img-src http: https: data:; media-src http: https:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"><style>
    :root{color-scheme:light;--reader-size:${fontSize}px;--bg:#ffffff;--ink:#253733;--muted:#5d706d;--line:#e4eae7;--accent:#176753;--soft:#f4f7f5}
    :root[data-theme="dark"]{color-scheme:dark;--bg:#1c2522;--ink:#e1e9e4;--muted:#96aaa0;--line:#2e3a34;--accent:#9bd4b7;--soft:#24312a}
    *{box-sizing:border-box}[hidden]{display:none!important}html{background:${bg};color:${ink};overflow-wrap:anywhere;scrollbar-width:thin;scrollbar-color:${line} transparent}
    body{margin:0;font:var(--reader-size)/1.9 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif;-webkit-font-smoothing:antialiased}
    .document{max-width:800px;margin:auto;padding:44px 48px 90px}.article-feed{font-size:13px;font-weight:600;letter-spacing:.2px;color:${accent};margin:0 0 14px}
    .article-title{font:600 32px/1.5 "Songti SC","Noto Serif CJK SC",ui-serif,Georgia,serif;letter-spacing:.2px;margin:0 0 20px}
    .article-meta{display:flex;flex-wrap:wrap;gap:8px 20px;font:13px/1.6 -apple-system,BlinkMacSystemFont,sans-serif;color:${muted};padding-bottom:24px;border-bottom:1px solid ${line};margin-bottom:30px}
    .retained{display:block;color:${muted};font-size:11px;padding:12px 15px;background:${soft};border-radius:5px;margin-bottom:25px}
    p,ul,ol,dl,figure,blockquote,pre,table{margin:0 0 1.4em}h1,h2,h3,h4,h5,h6{line-height:1.5;margin:1.7em 0 .7em;font-weight:650}h1{font-size:1.6em}h2{font-size:1.35em}h3{font-size:1.15em}
    .article-content>:first-child{margin-top:0}a{color:${accent};text-underline-offset:4px}img,video,picture{max-width:100%;height:auto;border-radius:6px}audio{max-width:100%}img{display:block;margin:1.4em auto}
    pre{overflow:auto;padding:18px;background:${soft};border:1px solid ${line};border-radius:6px;line-height:1.65;font-size:.82em;white-space:pre-wrap}code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.88em;background:${soft};border-radius:3px;padding:2px 4px}pre code{padding:0;font-size:inherit}
    blockquote{margin-left:0;margin-right:0;border-left:3px solid ${accent};padding:8px 20px;color:${muted};background:${soft}}blockquote p:last-child{margin-bottom:0}
    table{display:block;max-width:100%;overflow:auto;border-collapse:collapse;font-size:.88em}th,td{padding:10px 13px;border:1px solid ${line};text-align:left}th{background:${soft}}figure{margin-left:0;margin-right:0}figcaption{font-size:.8em;color:${muted};text-align:center}
    hr{border:0;border-top:1px solid ${line};margin:2em 0}.plain-text{white-space:pre-wrap}.content-empty{color:${muted}}.article-end{margin-top:55px;border-top:1px solid ${line};padding-top:20px;font-size:11px;color:${muted};letter-spacing:.5px}
    .image-error{padding:20px;border:1px dashed ${line};border-radius:6px;background:${soft};color:${muted};font-size:12px;text-align:center;margin:1.4em 0}.image-error a{margin-left:12px}
    .attachments{margin:32px 0;padding:18px 20px;background:var(--soft);border:1px solid var(--line);border-radius:10px}.attachments h2{font-size:14px;margin:0 0 10px}.attachments a{display:block;font-size:14px}.attachments small{display:block;margin:4px 0 10px;color:var(--muted)}
    ::highlight(hits){background-color:#ffe5a0;color:#1d302e}::highlight(current){background-color:#ffad58;color:#13231c}
    @media(max-width:600px){.document{padding:28px 22px 64px}.article-title{font-size:26px}.article-meta{margin-bottom:24px;padding-bottom:22px}}
    </style></head><body><article class="document"><header><div class="article-feed">${escapeHTML(article.feedTitle || article.feedID || '阅读归档')}</div><h1 class="article-title">${escapeHTML(articleTitle(article))}</h1><div class="article-meta">${metadata.map(text => `<span>${escapeHTML(text)}</span>`).join('')}</div></header>${article.source_deleted_at ? '<aside class="retained">历史保留 · 这篇文章已从原始库移除，归档中仍保留当时的内容。</aside>' : ''}<section class="article-content">${body}</section>${attachmentList(article)}<footer class="article-end">已到文末 · NetNewsWire 阅读归档</footer></article><script data-reader-script nonce="${nonce}" src="${escapeHTML(helperURL)}"></script></body></html>`;
}


export {articleBody, articleTitle, articleURL, attachments, byline, escapeHTML, formatDate, readerDocument, safeURL};
