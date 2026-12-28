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
  manual: '儲存頁面',
  add_slide: '新增頁面',
  move_slide: '移動頁面',
  delete_slide: '刪除頁面',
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
  const md = el('markdown'),
    frame = el('deck'),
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
  const drafts = new Map(),
    pending = new Map()
  const current = () => slides.find((s) => s.id === selected)
  const position = () => slides.indexOf(current())
  const editing = () => !md.hidden

  const mentions = createMentions({
    api,
    prompt,
    heading,
    snapshot: () => ({ slides, revision }),
    tab,
  })

  function renderStatus() {
    const draft = drafts.get(selected)
    const conflict = draft && draft.original !== current().content
    el('draftState').textContent = pending.has(selected)
      ? '儲存中'
      : conflict
        ? '原頁已變更'
        : draft
          ? '未儲存'
          : ''
    el('discard').hidden = !draft || !editing()
    el('save').hidden = !editing()
    el('save').disabled = !draft || !draft.text.trim() || pending.has(selected)
    for (const button of el('slides').querySelectorAll('button')) {
      button.classList.toggle('dirty', drafts.has(button.dataset.id))
    }
  }
  function select(id, navigate = true) {
    const page = slides.find((s) => s.id === id)
    if (!page) return
    selected = sessionStorage['slide-' + slug] = id
    if (navigate && reveal && reveal.getCurrentSlide()?.id !== id) reveal.slide(position())
    const value = drafts.get(id)?.text ?? page.content
    if (md.value !== value) md.value = value
    for (const button of el('slides').querySelectorAll('button')) {
      button.setAttribute('aria-current', String(button.dataset.id === id))
      if (button.dataset.id === id) button.scrollIntoView({ block: 'nearest', inline: 'nearest' })
    }
    el('caption').textContent = heading(page)
    el('position').textContent = `${position() + 1} / ${slides.length}`
    el('up').disabled = el('prev').disabled = position() === 0
    el('down').disabled = el('next').disabled = position() === slides.length - 1
    el('remove').disabled = slides.length === 1
    el('scope').options[0].textContent = '目前頁面 · 第 ' + (position() + 1) + ' 頁'
    renderStatus()
  }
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
  function updateDeck(data, focus) {
    revision = data.revision
    document.title = data.title + ' · Reveal.js Teams'
    el('title').textContent = data.title
    if (deckRevision === data.deck_revision) return
    const index = Math.max(0, position())
    const fragment = reveal?.getIndices().f
    const previous = selected
    const checked = new Set([...el('targets').querySelectorAll(':checked')].map((c) => c.value))
    slides = data.slides
    deckRevision = data.deck_revision
    el('total').textContent = slides.length
    el('slides').innerHTML = slides
      .map(
        (s, i) => `<button data-id="${s.id}" title="${esc(heading(s))}">
      <small>${String(i + 1).padStart(2, '0')}</small><span>${esc(heading(s))}</span></button>`,
      )
      .join('')
    el('targets').innerHTML = slides
      .map(
        (s, i) =>
          `<label><input type="checkbox" value="${s.id}" ${checked.has(s.id) ? 'checked' : ''}>${i + 1} · ${esc(heading(s))}</label>`,
      )
      .join('')
    const next =
      slides.find((s) => s.id === focus) || current() || slides[Math.min(index, slides.length - 1)]
    select(next.id, false)
    mentions.refresh()
    loadDeck(next.id === previous ? fragment : -1)
    if (focus && next.id === focus) {
      mode(true)
      md.setSelectionRange(3, md.value.trimEnd().length)
    }
  }
  function mode(edit) {
    md.hidden = !edit
    el('stage').hidden = edit
    el('edit').setAttribute('aria-pressed', edit)
    el('preview').setAttribute('aria-pressed', !edit)
    if (edit) md.focus()
    else reveal?.layout()
    renderStatus()
  }
  el('edit').onclick = () => mode(true)
  el('preview').onclick = () => mode(false)
  el('slides').onclick = (e) => {
    const b = e.target.closest('[data-id]')
    if (b) select(b.dataset.id)
  }
  el('prev').onclick = () => select(slides[position() - 1].id)
  el('next').onclick = () => select(slides[position() + 1].id)
  md.oninput = () => {
    const old = drafts.get(selected)
    if (md.value === current().content && !pending.has(selected)) drafts.delete(selected)
    else
      drafts.set(selected, {
        original: old?.original ?? current().content,
        base: old?.base ?? revision,
        text: md.value,
      })
    renderStatus()
  }
  el('discard').onclick = () => {
    if (confirm('捨棄這一頁的草稿，載入最新版？')) {
      drafts.delete(selected)
      select(selected)
    }
  }
  window.addEventListener('beforeunload', (event) => {
    if (drafts.size || (settings && el('rules').value !== settings.custom) || prompt.value) {
      event.preventDefault()
      event.returnValue = true
    }
  })
  async function enqueue(fields, button) {
    const body = { id: uid(), author: author(), base_revision: revision, ...fields }
    button.disabled = true
    try {
      return await api('/commands', 'POST', body)
    } finally {
      button.disabled = false
      schedule()
    }
  }
  el('save').onclick = async () => {
    const id = selected,
      draft = drafts.get(id)
    if (!draft || pending.has(id)) return
    pending.set(id, null)
    try {
      const cmd = await enqueue(
        { kind: 'manual', slide_id: id, content: draft.text, base_revision: draft.base },
        el('save'),
      )
      pending.set(id, cmd.id)
    } catch (err) {
      pending.delete(id)
      throw err
    } finally {
      renderStatus()
    }
  }
  let creating
  el('add').onclick = async () => {
    const cmd = await enqueue({ kind: 'add_slide', after_slide_id: selected }, el('add'))
    creating = cmd.id
  }
  for (const [name, delta] of [
    ['up', -1],
    ['down', 1],
  ]) {
    el(name).onclick = () =>
      enqueue({ kind: 'move_slide', slide_id: selected, to_index: position() + delta }, el(name))
  }
  el('remove').onclick = async () => {
    const id = selected
    if (
      confirm(
        '刪除「' + heading(current()) + '」？' + (drafts.has(id) ? '此頁尚有未儲存的草稿。' : ''),
      )
    ) {
      await enqueue({ kind: 'delete_slide', slide_id: id }, el('remove'))
    }
  }
  function tab(name) {
    active = name
    document.querySelectorAll('[data-tab]').forEach((b) => {
      b.setAttribute('aria-pressed', b.dataset.tab === active)
      el(b.dataset.tab).hidden = b.dataset.tab !== active
    })
    if (name === 'versions') loadHistory()
  }
  document.querySelectorAll('[data-tab]').forEach((b) => (b.onclick = () => tab(b.dataset.tab)))
  el('scope').onchange = () => {
    el('targets').hidden = el('scope').value !== 'many'
    if (!el('targets').hidden && !el('targets').querySelector(':checked')) {
      el('targets').querySelectorAll('input')[position()].checked = true
    }
  }
  el('compose').onsubmit = async (e) => {
    e.preventDefault()
    const scope = el('scope').value
    const ids =
      scope === 'current'
        ? [selected]
        : scope === 'many'
          ? [...el('targets').querySelectorAll(':checked')].map((b) => b.value)
          : []
    if (scope === 'many' && !ids.length) return say('請選取頁面')
    const text = prompt.value
    const fields = await mentions.prepare(ids)
    if (!fields || prompt.value !== text) return
    if (fields.mode !== 'discuss' && fields.slide_ids.some((id) => drafts.has(id)))
      return say('請先儲存所選頁面的草稿')
    if (el('send').disabled) return
    await enqueue({ kind: 'agent', text, ...fields }, el('send'))
    if (text === prompt.value) mentions.clear()
    el('messages').scrollTop = 0
  }
  document.addEventListener('keydown', (e) => {
    if (!(e.ctrlKey || e.metaKey) || e.isComposing) return
    if (e.key.toLowerCase() === 's' && editing()) {
      e.preventDefault()
      el('save').click()
    }
    if (e.key === 'Enter' && e.target === prompt) {
      e.preventDefault()
      el('send').click()
    }
  })

  function card(c) {
    const conflict = c.status === 'needs_confirmation'
    const mine = c.author.anon_id === author().anon_id
    const missing = c.targets.some((id) => !slides.some((s) => s.id === id))
    const retry = conflict && mine && !missing
    const page = slides.find((s) => s.id === c.slide_id)
    const details =
      c.kind === 'manual' && conflict
        ? `<details><summary>比對內容</summary><p>最新版</p><pre>${esc(page?.content || '頁面已刪除')}</pre><p>送出的內容</p><pre>${esc(c.content)}</pre></details>`
        : ''
    return `<article class="message ${c.status}" data-cmd="${esc(c.id)}">
      <div class="row"><strong>${esc(c.author.name)}</strong><small>${timestamp(c.created_at)}</small><small class="push">${labels[c.status]}</small></div>
      ${c.kind === 'agent' ? mentions.summary(c) : ''}
      <p>${esc(c.text || kinds[c.kind])}</p>
      ${c.reply ? `<div class="reply">${esc(c.reply)}</div>` : ''}${details}
      <div class="row">
      ${retry ? `<button data-decision="retry">${c.kind === 'manual' ? '覆蓋最新版' : '以最新版重試'}</button>` : ''}
      ${conflict && mine ? '<button data-decision="cancel">取消</button>' : ''}
      ${c.reply && c.kind === 'agent' ? '<button data-decision="copy">複製回覆</button>' : ''}
      ${c.commit_sha ? `<code class="push">${esc(c.commit_sha.slice(0, 8))}</code>` : ''}</div>
      </article>`
  }
  function renderMessages() {
    const open = (c) => ['queued', 'running', 'needs_confirmation'].includes(c.status)
    const waiting = commands.filter(open)
    el('pending').textContent = waiting.length || ''
    const visible = commands
      .filter((c) => !open(c) && (c.kind === 'agent' || c.status === 'failed'))
      .reverse()
    const lost = [...drafts.keys()].filter((id) => !slides.some((s) => s.id === id))
    const messages =
      lost
        .map(
          (id) =>
            `<article class="message failed">頁面已刪除，草稿仍在此分頁。<button data-lost="${id}">複製草稿</button><button data-drop="${id}">捨棄</button></article>`,
        )
        .join('') + [...waiting, ...visible].map(card).join('')
    el('messages').innerHTML =
      messages || '<div class="empty">輸入指令後，團隊成員都能看到對話與處理進度。</div>'
  }
  el('messages').onclick = async (e) => {
    const { decision, lost, drop } = e.target.dataset
    if (lost) return copy(drafts.get(lost).text)
    if (drop && confirm('捨棄已刪除頁面的草稿？')) {
      drafts.delete(drop)
      renderMessages()
    }
    if (!decision) return
    const cmd = commands.find((c) => c.id === e.target.closest('[data-cmd]').dataset.cmd)
    if (decision === 'copy') return copy(cmd.reply)
    if (decision === 'retry' && cmd.kind === 'manual' && !confirm('用送出的內容覆蓋最新版？'))
      return
    await api('/commands/' + cmd.id + '/confirm', 'POST', {
      decision,
      anon_id: author().anon_id,
      base_revision: revision,
    })
    if (decision === 'retry' && cmd.kind === 'manual') pending.set(cmd.slide_id, cmd.id)
    schedule()
  }
  async function loadHistory() {
    const items = await api('/history')
    mentions.history(items)
    el('log').innerHTML = items
      .map(
        (v) =>
          `<article><strong>${esc(v.summary)}</strong><div class="row"><small>${esc(v.author)} · ${timestamp(v.timestamp)}</small><code class="push" title="${v.sha}">${v.sha.slice(0, 8)}</code></div>${mentions.actions(v.sha)}</article>`,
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
  el('rules').oninput = () => (el('saveRules').disabled = el('rules').value === settings.custom)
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

  async function sync() {
    commands = await api('/commands')
    const data = await api('/slides')
    let focus
    for (const cmd of commands) {
      if (['running', 'queued'].includes(cmd.status)) continue
      if (cmd.id === creating) {
        creating = null
        if (selected === cmd.after_slide_id) focus = cmd.new_slide_id
      }
      const id = cmd.slide_id
      if (id && pending.get(id) === cmd.id) {
        pending.delete(id)
        if (cmd.status === 'done') {
          const draft = drafts.get(id)
          if (draft?.text === cmd.content) drafts.delete(id)
          else if (draft)
            Object.assign(draft, {
              original: cmd.content,
              base: cmd.commit_sha || cmd.base_revision,
            })
          say('已儲存')
        } else tab('chat')
      }
    }
    const changed = data.revision !== revision
    updateDeck(data, focus)
    renderStatus()
    renderMessages()
    if (changed) {
      await loadFiles()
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
      await sync()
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
  el('backend').textContent = {
    local: '本機模擬',
    pi: 'Pi',
    durable: 'Pi Durable',
    http: 'HTTP 模型',
  }[state.backend]
  await refresh()
  const source = new EventSource('/api/projects/' + slug + '/events?since=' + state.seq)
  source.onmessage = schedule
  source.onerror = () => (el('connection').textContent = '重連中')
  source.onopen = () => {
    if (el('connection').textContent) schedule()
    el('connection').textContent = ''
  }
}
