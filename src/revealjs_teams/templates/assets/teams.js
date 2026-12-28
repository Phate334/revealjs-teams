export const el = (id) => document.getElementById(id)
export const esc = (value) =>
  String(value).replace(
    /[&<>"]/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c],
  )
export const uid = () =>
  Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) =>
    b.toString(16).padStart(2, '0'),
  ).join('')
export const slug = location.pathname.split('/')[2]
export const author = () => ({ name: localStorage.teamsName, anon_id: localStorage.teamsAnonId })
export async function request(path = '', method = 'GET', data) {
  const upload = data instanceof FormData
  const response = await fetch('/api/projects' + path, {
    method,
    headers: upload ? {} : { 'Content-Type': 'application/json' },
    body: upload ? data : JSON.stringify(data),
  })
  const result = await response.json().catch(() => ({}))
  if (!response.ok)
    throw Error(
      typeof result.detail === 'string' ? result.detail : '操作失敗，請檢查輸入內容或稍後再試。',
    )
  return result
}
let timer
export function say(text) {
  el('notice').textContent = text
  clearTimeout(timer)
  timer = setTimeout(() => (el('notice').textContent = ''), 4600)
}
window.onunhandledrejection = (e) => say(e.reason.message || '操作失敗')
export async function copy(text) {
  if (!navigator.clipboard) return window.prompt('請複製以下內容', text)
  await navigator.clipboard.writeText(text)
  say('已複製')
}
document.documentElement.dataset.theme = localStorage.teamsTheme || 'dark'
el('theme').onclick = () => {
  const root = document.documentElement
  localStorage.teamsTheme = root.dataset.theme = root.dataset.theme === 'dark' ? 'light' : 'dark'
}
if (!localStorage.teamsAnonId) localStorage.teamsAnonId = uid()
const identity = el('identity')
el('user').onclick = () => {
  el('who').value = author().name || ''
  identity.showModal()
}
identity.oncancel = (e) => {
  if (!author().name) e.preventDefault()
}
el('nameForm').onsubmit = (e) => {
  e.preventDefault()
  const name = el('who').value.trim()
  if (!name || /[<>]/.test(name)) {
    el('who').setCustomValidity('請輸入名稱，不可含有 < 或 >')
    el('who').reportValidity()
    return
  }
  el('user').textContent = localStorage.teamsName = name
  identity.close()
}
el('who').oninput = (e) => e.target.setCustomValidity('')
el('user').textContent = author().name || '設定名稱'
if (!author().name) el('user').click()

async function home() {
  el('home').hidden = false
  let projects = [],
    editing,
    touched
  const title = el('projectTitle'),
    id = el('slug'),
    dialog = el('projectDialog')
  function render() {
    const query = el('filter').value.trim().toLowerCase()
    const list = projects.filter(
      (p) => p.title.toLowerCase().includes(query) || p.slug.includes(query),
    )
    el('count').textContent = projects.length + ' 份'
    el('projects').innerHTML =
      list
        .map(
          (p) => `<article class="project row">
      <a class="projectLink" href="/p/${p.slug}/edit" title="開啟團隊工作區">
      <span class="tile" aria-hidden="true"></span>
      <span><strong>${esc(p.title)}</strong><small>/p/${p.slug}/ · ${p.slide_count} 頁</small></span></a>
      <a ${p.slide_count ? '' : 'hidden'} class="button" target="_blank" rel="noopener" href="/p/${p.slug}/">▶ 播放</a>
      <details><summary aria-label="${esc(p.title)} 的更多操作">•••</summary>
        <div class="menu">
        <button ${p.slide_count ? '' : 'hidden'} data-action="copy" data-id="${p.slug}">複製播放連結</button>
        <a ${p.slide_count ? '' : 'hidden'} class="button" href="/api/projects/${p.slug}/download">下載 ZIP</a>
        <button data-action="rename" data-id="${p.slug}">重新命名</button>
        <button data-action="delete" data-id="${p.slug}" class="danger">刪除簡報</button>
        </div></details>
      </article>`,
        )
        .join('') ||
      `<div class="empty">${projects.length ? '找不到符合的簡報' : '還沒有簡報，建立第一份簡報開始協作。'}</div>`
  }
  function showForm(p) {
    editing = p
    touched = !!p
    title.value = p?.title || ''
    id.value = p?.slug || ''
    id.disabled = !!p
    el('heading').textContent = p ? '重新命名' : '建立簡報'
    el('submitProject').textContent = p ? '儲存' : '建立簡報'
    el('address').textContent = p ? '變更標題會保留原網址' : '小寫英數，可用連字號分段'
    dialog.showModal()
  }
  el('create').onclick = () => showForm()
  el('close').onclick = () => dialog.close()
  title.oninput = () => {
    if (!touched)
      id.value = title.value
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, '-')
        .slice(0, 63)
        .replace(/^-|-$/g, '')
    preview()
  }
  function preview() {
    el('address').textContent = '/p/' + (id.value || '…') + '/'
  }
  id.oninput = () => {
    touched = true
    preview()
  }
  el('projectForm').onsubmit = async (e) => {
    e.preventDefault()
    el('submitProject').disabled = true
    try {
      if (editing) {
        await request('/' + editing.slug, 'PATCH', {
          author: author(),
          title: title.value,
          base_revision: editing.revision,
        })
        dialog.close()
        await refresh()
      } else {
        const p = await request('', 'POST', {
          title: title.value,
          slug: id.value,
          creator: author().name,
        })
        location.assign('/p/' + p.slug + '/edit')
      }
    } catch (error) {
      title.setCustomValidity(error.message)
      title.reportValidity()
      title.setCustomValidity('')
    } finally {
      el('submitProject').disabled = false
    }
  }
  document.addEventListener('click', async (e) => {
    const menu = e.target.closest('summary')
    document.querySelectorAll('details[open]').forEach((d) => {
      if (!d.contains(menu)) d.open = false
    })
    const { action, id } = e.target.dataset
    if (!action) return
    const p = projects.find((p) => p.slug === id)
    if (action === 'copy') await copy(location.origin + '/p/' + id + '/')
    if (action === 'rename') showForm(p)
    if (
      action === 'delete' &&
      confirm('永久刪除「' + p.title + '」及其所有版本和資料？此操作無法復原。')
    ) {
      await request('/' + id, 'DELETE')
      await refresh()
    }
  })
  el('filter').oninput = render
  async function refresh() {
    projects = await request()
    render()
  }
  await refresh()
}
if (slug) import('./editor.js').then((module) => module.editor())
else home()
