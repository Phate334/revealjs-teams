import { createMentions } from './mentions.js'
import { author, copy, el, esc, request, say, slug, uid } from './teams.js'

const labels = {
  queued: '排隊中',
  running: '執行中',
  needs_confirmation: '待確認',
  done: '完成',
  cancelled: '已取消',
  failed: '失敗',
}
const kinds = {
  agent: '指令',
  rename: '重新命名',
  rules: '更新規則',
  upload: '上傳檔案',
}
const timestamp = (t) =>
  new Date(t * 1000).toLocaleString('zh-TW', {
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
const heading = (s) =>
  s.content
    .split('\n')
    .find((line) => line.trim())
    ?.replace(/^#+\s*/, '')
    .slice(0, 60) || '未命名頁面'
const api = (path, method, data) => request('/' + slug + path, method, data)

export async function editor() {
  el('editor').hidden = el('tools').hidden = false
  const play = '/p/' + slug + '/'
  el('play').href = play
  el('copy').onclick = () => copy(location.origin + play)
  el('zip').href = '/api/projects/' + slug + '/download'
  const frame = el('deck'),
    prompt = el('prompt')
  let slides = [],
    revision,
    deckRevision,
    commands = [],
    settings,
    active = 'chat'
  let selected = sessionStorage['slide-' + slug],
    reveal,
    loading = false
  const current = () => slides.find((s) => s.id === selected)
  const position = () => slides.indexOf(current())
  const mentions = createMentions({
    api,
    prompt,
    heading,
    snapshot: () => ({ slides, revision }),
  })

  function select(id, navigate = true) {
    const page = slides.find((s) => s.id === id)
    if (!page) return
    selected = sessionStorage['slide-' + slug] = id
    if (navigate && reveal && reveal.getCurrentSlide()?.id !== id) reveal.slide(position())
    for (const button of el('slides').querySelectorAll('button')) {
      button.setAttribute('aria-current', String(button.dataset.id === id))
      if (button.dataset.id === id) button.scrollIntoView({ block: 'nearest', inline: 'nearest' })
    }
    el('caption').textContent = heading(page)
    el('position').textContent = `${position() + 1} / ${slides.length}`
    el('prev').disabled = position() === 0
    el('next').disabled = position() === slides.length - 1
  }
  function begin() {
    tab('chat')
    prompt.focus()
  }
  el('start').onclick = begin
  function loadDeck(fragment) {
    loading = true
    reveal = undefined
    frame.onload = () => {
      const player = frame.contentWindow.Reveal
      if (!player) return
      const ready = () => {
        reveal = player
        player.slide(position(), 0, fragment ?? -1)
        loading = false
        player.on('slidechanged', (e) => {
          if (reveal === player && !loading) select(e.currentSlide.id, false)
        })
      }
      if (player.isReady()) ready()
      else player.on('ready', ready)
    }
    // Change the URL on a deck commit only. A hash-only change would keep stale Markdown.
    frame.contentWindow.location.replace(play + '?v=' + deckRevision + '#/' + selected)
  }
  function updateDeck(data) {
    revision = data.revision
    document.title = data.title + ' · Reveal.js Teams'
    el('title').textContent = data.title
    if (deckRevision === data.deck_revision) return
    const index = Math.max(0, position())
    const fragment = reveal?.getIndices().f
    const previous = selected
    slides = data.slides
    deckRevision = data.deck_revision
    el('total').textContent = slides.length
    el('slides').innerHTML = slides
      .map(
        (s, i) => `<button data-id="${s.id}" title="${esc(heading(s))}">
      <small>${String(i + 1).padStart(2, '0')}</small><span>${esc(heading(s))}</span></button>`,
      )
      .join('')
    const empty = slides.length === 0
    el('welcome').hidden = !empty
    for (const name of ['navigation', 'deck', 'play', 'zip', 'copy', 'insertPage'])
      el(name).hidden = empty
    mentions.refresh()
    if (empty) return
    const next = current() || slides[Math.min(index, slides.length - 1)]
    select(next.id, false)
    loadDeck(next.id === previous ? fragment : -1)
  }
  el('slides').onclick = (e) => {
    const b = e.target.closest('[data-id]')
    if (b) select(b.dataset.id)
  }
  el('prev').onclick = () => select(slides[position() - 1].id)
  el('next').onclick = () => select(slides[position() + 1].id)
  window.addEventListener('beforeunload', (event) => {
    if ((settings && el('rules').value !== settings.custom) || prompt.value) {
      event.preventDefault()
      event.returnValue = true
    }
  })
  function tab(name) {
    active = name
    document.querySelectorAll('[data-tab]').forEach((b) => {
      b.setAttribute('aria-pressed', b.dataset.tab === active)
      el(b.dataset.tab).hidden = b.dataset.tab !== active
    })
    if (name === 'versions') loadHistory()
    if (name === 'files') loadFiles()
  }
  document.querySelectorAll('[data-tab]').forEach((b) => (b.onclick = () => tab(b.dataset.tab)))
  el('compose').onsubmit = async (e) => {
    e.preventDefault()
    const text = prompt.value
    const fields = await mentions.prepare()
    if (!fields || prompt.value !== text) return
    if (el('send').disabled) return
    el('send').disabled = true
    try {
      await api('/commands', 'POST', { id: uid(), author: author(), text, ...fields })
    } finally {
      el('send').disabled = false
      schedule()
    }
    if (text === prompt.value) mentions.clear()
    el('messages').scrollTop = 0
  }
  document.addEventListener('keydown', (e) => {
    if (!(e.ctrlKey || e.metaKey) || e.isComposing) return
    if (e.key === 'Enter' && e.target === prompt) {
      e.preventDefault()
      el('send').click()
    }
  })

  function card(c) {
    const conflict = c.status === 'needs_confirmation'
    const mine = c.author.anon_id === author().anon_id
    const missing = c.page_refs?.some((ref) => !slides.some((s) => s.id === ref.id))
    const retry = conflict && mine && !missing
    const status =
      c.status === 'done' && c.kind === 'agent' && !c.commit_sha && c.mode === 'edit'
        ? '未變更簡報'
        : labels[c.status]
    return `<article class="message ${c.status}" data-cmd="${esc(c.id)}">
      <div class="row"><strong>${esc(c.author.name)}</strong><small>${timestamp(c.created_at)}</small><small class="push">${status}</small></div>
      ${c.kind === 'agent' ? mentions.summary(c) : ''}
      <p>${esc(c.text || kinds[c.kind])}</p>
      ${c.reply ? `<div class="reply">${esc(c.reply)}</div>` : ''}
      <div class="row">
      ${retry ? `<button data-decision="retry">以最新版重試</button>` : ''}
      ${conflict && mine ? '<button data-decision="cancel">取消</button>' : ''}
      ${c.reply && c.kind === 'agent' ? '<button data-decision="copy">複製回覆</button>' : ''}
      ${c.commit_sha ? `<button class="push" data-version="${c.commit_sha}" title="查看版本差異">${esc(c.commit_sha.slice(0, 8))}</button>` : ''}</div>
      </article>`
  }
  function renderMessages() {
    const open = (c) => ['queued', 'running', 'needs_confirmation'].includes(c.status)
    const waiting = commands.filter(open)
    el('pending').textContent = waiting.length || ''
    const visible = commands
      .filter((c) => !open(c) && (c.kind === 'agent' || c.status === 'failed'))
      .reverse()
    const messages = [...waiting, ...visible].map(card).join('')
    el('messages').innerHTML =
      messages ||
      '<div class="empty">這是全隊共用的對話。Agent 處理時，其他成員也能繼續提出需求。</div>'
  }
  el('messages').onclick = async (e) => {
    const { decision } = e.target.dataset
    if (!decision) return
    const cmd = commands.find((c) => c.id === e.target.closest('[data-cmd]').dataset.cmd)
    if (decision === 'copy') return copy(cmd.reply)
    await api('/commands/' + cmd.id + '/confirm', 'POST', {
      decision,
      anon_id: author().anon_id,
      base_revision: revision,
    })
    schedule()
  }
  const diff = el('diffDialog')
  el('closeDiff').onclick = () => diff.close()
  el('activity').addEventListener('click', async (e) => {
    const { version } = e.target.dataset
    if (!version) return
    const result = await api('/history/' + version)
    el('diffTitle').textContent = '版本差異 · ' + result.sha.slice(0, 8)
    el('patch').textContent = result.diff || '沒有可顯示的差異'
    diff.showModal()
    el('patch').scrollTop = 0
  })
  async function loadHistory() {
    const items = await api('/history')
    el('log').innerHTML = items
      .map(
        (v) =>
          `<article><strong>${esc(v.summary)}</strong><div class="row"><small>${esc(v.author)} · ${timestamp(v.timestamp)}</small><code class="push" title="${v.sha}">${v.sha.slice(0, 8)}</code></div><div class="row history-actions"><button data-version="${v.sha}" data-action="diff">查看差異</button></div></article>`,
      )
      .join('')
  }
  async function loadFiles() {
    const [refs, rules] = await Promise.all([api('/references'), api('/agents')])
    el('refs').innerHTML =
      refs
        .map(
          (f) =>
            `<div>${esc(f.path.replace('references/', ''))} <small>${Math.ceil(f.size / 1024)} KB</small></div>`,
        )
        .join('') || '<p>尚無參考資料</p>'
    if (!settings || el('rules').value === settings.custom) {
      settings = rules
      el('rules').value = rules.custom
      el('rules').disabled = false
    }
  }
  el('upload').onclick = () => el('file').click()
  el('file').onchange = async (e) => {
    const file = e.target.files[0]
    if (!file) return
    const form = new FormData()
    form.set('category', el('category').value)
    form.set('author', author().name)
    form.set('anon_id', author().anon_id)
    form.set('file', file)
    el('upload').disabled = true
    try {
      await api('/references/upload', 'POST', form)
      say('已上傳')
      await loadFiles()
    } finally {
      el('upload').disabled = false
      e.target.value = ''
    }
  }
  el('rules').oninput = () => (el('saveRules').disabled = el('rules').value === settings?.custom)
  el('saveRules').onclick = async () => {
    const custom = el('rules').value
    el('saveRules').disabled = true
    try {
      settings = await api('/agents', 'PUT', {
        author: author(),
        custom,
        base_revision: settings.revision,
      })
      if (el('rules').value === custom) el('rules').value = settings.custom
      say('已儲存規則')
    } finally {
      el('rules').oninput()
    }
  }

  async function sync(data) {
    commands = data.commands
    const changed = data.revision !== revision
    updateDeck(data)
    renderMessages()
    if (changed) {
      if (active === 'files') await loadFiles()
      if (active === 'versions') await loadHistory()
    }
  }
  let busy = false,
    again = false,
    timer
  async function refresh() {
    if (busy) {
      again = true
      return
    }
    busy = true
    try {
      await sync(await api('/state'))
    } catch (error) {
      say(error.message)
      setTimeout(schedule, 2000)
    } finally {
      busy = false
      if (again) {
        again = false
        schedule()
      }
    }
  }
  function schedule() {
    clearTimeout(timer)
    timer = setTimeout(refresh, 70)
  }
  const state = await api('/state')
  await sync(state)
  const source = new EventSource('/api/projects/' + slug + '/events?since=' + state.seq)
  source.onmessage = schedule
  source.onerror = () => (el('connection').textContent = '重連中')
  source.onopen = () => {
    if (el('connection').textContent) schedule()
    el('connection').textContent = ''
  }
}
