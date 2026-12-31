import {articleTitle, articleURL, attachments, byline, formatDate, safeURL} from './article.js';

const $ = id => document.getElementById(id);
const singleLine = text => String(text || '').replace(/[\s\u0000-\u001f]+/gu, ' ').trim();
const truncate = (text, length) => Array.from(text.slice(0, length * 2)).slice(0, length).join('');
const archiveLink = id => location.origin + location.pathname + '#' + new URLSearchParams({article: id});
const escapeText = text => text.replace(/[\\`*_\[\]<>~]/g, '\\$&').replace(/^([#>+-])(?=\s)/gm, '\\$1');
const link = (text, url) => `[${text}](${url.replace(/\(/g, '%28').replace(/\)/g, '%29')})`;
let toastTimer;

export function toast(message) {
  $('toast').textContent = message;
  $('toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $('toast').hidden = true; }, 3300);
}

export async function copyLink(id) {
  const url = archiveLink(id);
  try {
    await navigator.clipboard.writeText(url);
    toast('已复制本地归档链接');
  } catch {
    $('link-text').value = url;
    $('copy-dialog').showModal();
    $('link-text').select();
  }
}

// The template is inert. Never load media or parse the original, unsanitized RSS markup here.
function convertBody(body) {
  const template = document.createElement('template');
  template.innerHTML = body;
  const codeBlocks = [];
  const children = node => Array.from(node.childNodes, render).join('');
  const block = value => value.trim() ? '\n\n' + value.trim() + '\n\n' : '';
  function render(node) {
    if (node.nodeType === Node.TEXT_NODE) return escapeText(node.data.replace(/\s+/g, ' '));
    if (node.nodeType !== Node.ELEMENT_NODE || node.classList.contains('content-empty')) return '';
    if (node.classList.contains('plain-text')) return escapeText(node.textContent);
    const tag = node.localName;
    if (tag === 'br') return '\n';
    if (tag === 'hr') return block('---');
    if (tag === 'pre' || tag === 'code') {
      const value = node.textContent;
      let width = tag === 'pre' ? 3 : 1;
      for (const match of value.matchAll(/`+/g)) width = Math.max(width, match[0].length + 1);
      const fence = '`'.repeat(width);
      if (tag === 'code') return fence + value + fence;
      // HTML parsing strips NULs. Protect literal code from block whitespace normalization.
      const index = codeBlocks.push(fence + '\n' + value + (value.endsWith('\n') ? '' : '\n') + fence) - 1;
      return block('\0' + index + '\0');
    }
    if (tag === 'img') {
      const alt = escapeText(singleLine(node.getAttribute('alt')));
      const src = safeURL(node.getAttribute('src'));
      return src ? link(alt || '查看图片', src) : alt;
    }
    if (tag === 'video' || tag === 'audio') {
      const url = safeURL(node.getAttribute('src')) || safeURL(node.querySelector('source')?.getAttribute('src'));
      return url ? block(link(tag === 'video' ? '查看视频' : '收听音频', url)) : children(node);
    }
    if (tag === 'table') {
      const rows = Array.from(node.rows, row => Array.from(row.cells, cell => singleLine(children(cell)).replace(/\|/g, '\\|')));
      if (!rows.length) return children(node);
      const width = rows.reduce((n, row) => Math.max(n, row.length), 0);
      rows.splice(1, 0, Array(width).fill('---'));
      const caption = node.caption ? block(children(node.caption)) : '';
      return caption + block(rows.map(row => '| ' + row.join(' | ') + ' |').join('\n'));
    }
    const value = children(node);
    if (tag === 'a') {
      const url = safeURL(node.getAttribute('href'));
      if (node.querySelector('img')) return value;
      return url ? link(value.trim() || url, url) : value;
    }
    if (/^h[1-6]$/.test(tag)) return block('#'.repeat(Math.min(6, Number(tag[1]) + 1)) + ' ' + value.trim());
    if (['strong', 'b'].includes(tag)) return '**' + value + '**';
    if (['em', 'i'].includes(tag)) return '*' + value + '*';
    if (tag === 'blockquote') return block(value.trim().replace(/\n{2,}/g, '\n\n').replace(/^/gm, '> '));
    if (tag === 'li') {
      const list = node.parentElement;
      const n = list?.localName === 'ol' ? list.start + Array.from(list.children).indexOf(node) : null;
      return (n === null ? '- ' : n + '. ') + value.trim().replace(/\n/g, '\n  ') + '\n';
    }
    return ['p', 'div', 'section', 'figure', 'figcaption', 'ol', 'ul', 'dl', 'dd', 'dt', 'details', 'summary'].includes(tag) ? block(value) : value;
  }
  const text = children(template.content).trim().replace(/[ \t]+\n/g, '\n').replace(/\n{3,}/g, '\n\n')
    .replace(/\0(\d+)\0/g, (_, index) => codeBlocks[index]);
  const preview = singleLine(template.content.querySelector('p, .plain-text')?.textContent || template.content.textContent);
  return {text, preview};
}

// PKM uses Crockford base32 ULIDs for notes that can become other records.
function noteID() {
  const alphabet = '0123456789ABCDEFGHJKMNPQRSTVWXYZ';
  let id = BigInt(Date.now());
  for (const b of crypto.getRandomValues(new Uint8Array(10))) id = (id << 8n) | BigInt(b);
  let result = '';
  for (let n = 0; n < 26; n++, id >>= 5n) result = alphabet[Number(id & 31n)] + result;
  return result;
}

function prepare(article, body, selection) {
  const title = singleLine(articleTitle(article));
  const source = [article.feedTitle || article.feedID, byline(article), formatDate(article.datePublished ?? article.dateArrived)]
    .map(singleLine).filter(Boolean).join(' · ');
  const local = archiveLink(article.articleID);
  const url = articleURL(article);
  const original = url && url.length <= 2048 ? url : null;
  const {text, preview} = convertBody(body);
  const files = attachments(article).map(file => '- ' + link(escapeText(singleLine(file.name)), file.url));
  const content = [text, files.length ? '## 文章附件\n\n' + files.join('\n') : ''].filter(Boolean).join('\n\n');
  const origin = [url && link('阅读原文', url), link('打开本地归档', local)].filter(Boolean).join(' · ');
  const details = [escapeText(source), origin].join('\n\n');
  const excerpt = selection ? escapeText(selection) : content;
  const intro = [Array.from(title).length > 60 && escapeText(truncate(title, 500)), escapeText(truncate(source, 500)), original && link('打开本地归档', local)]
    .filter(Boolean).join('\n\n');
  // Keep the excerpt within PKM's 12,000-character bookmark limit. Never clip a full note.
  const long = Array.from((intro + '\n\n' + excerpt).slice(0, 24001)).length > 12000;
  const quote = long ? truncate(excerpt, 600).trimEnd() + '…（节选）' : excerpt;
  const bookmark = `${original || local} ${truncate(title, 360)}\n${intro}` + (quote ? '\n\n' + quote : '');
  const noteBody = new Blob([[
    'source_url: ' + JSON.stringify(original || local),
    'source_title: ' + JSON.stringify(truncate(title, 160)),
    'tags: ["NetNewsWire"]', '---', '', '# ' + escapeText(title), '', details, '', content, '',
  ].join('\n')]);
  // Each saved copy must be addressable independently in the Vault.
  const makeNote = () => new Blob([
    '---\nid: ', noteID(), '\ntype: note\ncreated: ', new Date().toISOString(), '\n', noteBody,
  ], {type: 'text/markdown;charset=utf-8'});
  const stem = truncate(title.replace(/[\\/:*?"<>|]+/g, '-').replace(/^[. ]+|[. ]+$/g, ''), 46) || '文章';
  const suffix = article.articleID.replace(/[^a-z0-9_-]/gi, '').slice(-10);
  return {title, source, bookmark, preview: selection || preview, long, original, hasBody: !!content, makeNote,
    fileName: `${stem} - NNW${suffix ? '-' + suffix : ''}.md`};
}

function status(message, error = false) {
  $('capture-status').textContent = message;
  $('capture-status').classList.toggle('error', error);
  $('capture-status').hidden = !message;
  if (message) $('capture-status').scrollIntoView({block: 'nearest'});
}

function download({fileName, makeNote}) {
  const url = URL.createObjectURL(makeNote());
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = fileName;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
  status('已发起下载。将 .md 文件放入 PKM 笔记 Vault 的 Notes 文件夹，再打开「知识库 → 笔记」。');
}

async function saveNote(draft) {
  if (!window.showSaveFilePicker) return download(draft);
  const button = $('save-note');
  button.disabled = true;
  try {
    const handle = await window.showSaveFilePicker({
      id: 'nnw-pkm-notes', suggestedName: draft.fileName,
      types: [{description: 'Markdown 笔记', accept: {'text/markdown': ['.md']}}],
      excludeAcceptAllOption: true,
    });
    if (!/^[^.].*\.md$/i.test(handle.name)) return status('请选择可见的 .md 文件。', true);
    if ((await handle.getFile()).size) return status('同名文件已有内容，未覆盖。可在 PKM 查看，或改名另存。', true);
    const note = draft.makeNote();
    await note.stream().pipeTo(await handle.createWritable());
    if ((await handle.getFile()).size !== note.size) throw new Error('Incomplete write');
    status('已保存 ' + handle.name + '。若已放入 Vault 的 Notes 文件夹，请重新打开「知识库 → 笔记」查看。');
  } catch (error) {
    if (error.name === 'AbortError') return status('已取消保存。');
    status('未能确认保存，请检查目标文件。也可以下载后手动放入 Notes 文件夹。', true);
    button.textContent = '下载 Markdown';
    button.onclick = () => download(draft);
  } finally {
    button.disabled = false;
  }
}

export function openCapture(article, body, selection, notice = '') {
  const draft = prepare(article, body, selection);
  $('toast').hidden = true;
  $('pkm-title').textContent = draft.title;
  $('pkm-source').textContent = draft.source;
  $('capture-notice').textContent = notice;
  $('capture-notice').hidden = !notice;
  $('bookmark-details').open = false;
  $('bookmark-preview').hidden = !draft.hasBody && !selection;
  $('bookmark-preview').textContent = truncate(draft.preview, 240);
  $('bookmark-text').value = draft.bookmark;
  const excerpt = selection ? '选中的文字' : draft.hasBody ? '归档正文' : '来源信息';
  $('bookmark-info').textContent = (draft.original ? '原文链接' : '本地归档链接') +
    '和' + excerpt + (draft.long ? '。超过收藏上限，仅附开头 600 个字符。' : '。');
  $('copy-bookmark').onclick = async () => {
    try {
      await navigator.clipboard.writeText(draft.bookmark);
      status('已复制，请到 PKM 粘贴并保存。同一链接只保留一条收藏。');
    } catch {
      $('bookmark-details').open = true;
      $('bookmark-text').focus();
      $('bookmark-text').select();
      status('浏览器未允许自动复制。请手动复制选中的内容，再到 PKM 粘贴。', true);
    }
  };
  const picker = !!window.showSaveFilePicker;
  const sizeWarning = draft.makeNote().size > 4 * 1024 * 1024;
  $('note-info').textContent = (draft.hasBody ? '保留归档全文、来源和回链。图片以链接保留。' : '这篇文章没有归档正文，笔记仅保留标题和来源。') +
    (sizeWarning ? '文件超过 PKM 的 4 MiB 上限，请拆分后导入。' :
      (picker ? '保存到' : '下载后放入') + ' PKM 笔记 Vault 的 Notes 文件夹。');
  $('save-note').textContent = picker ? '保存 Markdown…' : '下载 Markdown';
  $('save-note').onclick = () => saveNote(draft);
  status('');
  $('pkm-dialog').showModal();
  $('pkm-dialog').scrollTop = 0;
}
