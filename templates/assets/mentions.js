import { el, esc, say } from './teams.js'

export function createMentions({ api, prompt, heading, snapshot, tab }) {
  const desktop = matchMedia('(min-width: 761px)')
  const menu = el('suggestions'),
    bindings = el('bindings'),
    scope = el('scope'),
    mode = el('mode')
  const diff = el('diffDialog')
  let pinned,
    versions,
    timer,
    ticket = 0,
    selected = 0,
    choices = [],
    token,
    hasVersion = false
  const initialPlaceholder = prompt.placeholder

  function layout() {
    for (const id of ['mode', 'insertPage', 'insertVersion']) el(id).hidden = !desktop.matches
    scope.querySelector('[value=many]').hidden = desktop.matches
    if (desktop.matches && scope.value === 'many') scope.value = 'current'
    el('targets').hidden = scope.value !== 'many'
    prompt.placeholder = desktop.matches ? '輸入指令，# 引用頁面，@ 引用版本' : initialPlaceholder
    if (!desktop.matches) close()
    refresh()
  }
  desktop.addEventListener('change', layout)
  layout()

  function close() {
    token = null
    choices = []
    menu.hidden = true
    prompt.removeAttribute('aria-activedescendant')
  }
  function insert(text, start = prompt.selectionStart, end = prompt.selectionEnd) {
    prompt.setRangeText(text, start, end, 'end')
    prompt.focus()
    prompt.dispatchEvent(new Event('input'))
  }
  function append(value) {
    const n = prompt.value.length
    insert((n && !/\s$/.test(prompt.value) ? ' ' : '') + value, n, n)
  }
  function cite(sha) {
    if (diff.open) diff.close()
    tab('chat')
    append('@' + sha.slice(0, 8) + ' ')
    mode.value = 'discuss'
  }
  el('insertPage').onclick = () => append('#')
  el('insertVersion').onclick = () => append('@')
  el('closeDiff').onclick = () => diff.close()
  el('log').onclick = async (e) => {
    const { version, action } = e.target.dataset
    if (!version) return
    if (action === 'cite') return cite(version)
    const result = await api('/history/' + version)
    el('diffTitle').textContent = '版本差異 · ' + result.sha.slice(0, 8)
    el('patch').textContent = result.diff || '沒有可顯示的差異'
    el('citeDiff').onclick = () => cite(result.sha)
    diff.showModal()
    el('patch').scrollTop = 0
  }
  function choose(index) {
    if (!token || !choices[index]) return
    const { start, end } = token
    const text = choices[index].tag
    close()
    insert(text + ' ', start, end)
  }
  function highlight() {
    Array.from(menu.children).forEach((node, i) =>
      node.setAttribute('aria-selected', i === selected),
    )
    menu.children[selected]?.scrollIntoView({ block: 'nearest' })
    prompt.setAttribute('aria-activedescendant', 'choice-' + selected)
  }
  function suggest() {
    close()
    if (!desktop.matches || !pinned || prompt.selectionStart !== prompt.selectionEnd) return
    const end = prompt.selectionStart
    const left = prompt.value.slice(0, end)
    const match = left.match(/(?<![a-zA-Z0-9_/\\])([#@])([^\s#@，。！？、]*)$/u)
    if (!match) return
    const start = end - match[0].length
    const query = match[2].toLowerCase()
    if (match[1] === '#') {
      if (/@[0-9a-f]{7,40}[ \t]+$/i.test(left.slice(0, start))) return
      choices = pinned.slides.map((slide, i) => ({ tag: '#' + (i + 1), title: heading(slide) }))
      choices.push({ tag: '#all', title: '全部頁面' })
    } else {
      if (!versions) {
        const current = pinned
        api('/history').then((items) => {
          versions = items
          if (pinned === current && document.activeElement === prompt) suggest()
        })
        return
      }
      choices = versions.map((v) => ({ tag: '@' + v.sha.slice(0, 8), title: v.summary }))
    }
    const tag = match[1] + query
    choices = choices
      .filter((c) => c.tag.startsWith(tag) || c.title.toLowerCase().includes(query))
      .sort((a, b) => Number(b.tag === tag) - Number(a.tag === tag))
      .slice(0, 8)
    if (!choices.length) return
    token = { start, end }
    selected = 0
    menu.innerHTML = choices
      .map(
        (c, i) =>
          '<button type="button" role="option" tabindex="-1" id="choice-' +
          i +
          '" data-index="' +
          i +
          '"><b>' +
          c.tag +
          '</b><span>' +
          esc(c.title) +
          '</span></button>',
      )
      .join('')
    menu.hidden = false
    highlight()
  }
  menu.onmousedown = (e) => e.preventDefault()
  menu.onclick = (e) => choose(Number(e.target.closest('button')?.dataset.index))
  prompt.addEventListener('blur', close)
  prompt.addEventListener('click', suggest)
  prompt.addEventListener('keydown', (e) => {
    if (menu.hidden || e.isComposing || e.ctrlKey || e.metaKey || e.shiftKey) return
    if (e.key === 'Escape') close()
    else if (e.key === 'Enter' || e.key === 'Tab') choose(selected)
    else if (['ArrowUp', 'ArrowDown'].includes(e.key)) {
      selected = (selected + (e.key === 'ArrowUp' ? -1 : 1) + choices.length) % choices.length
      highlight()
    } else {
      close()
      return
    }
    e.preventDefault()
  })

  // Pin the first mention to the deck actually displayed while composing.
  // The server repeats the resolution against this same revision at admission.
  function refresh() {
    clearTimeout(timer)
    ticket++
    if (!desktop.matches || !/[#@]/.test(prompt.value)) {
      pinned = null
      bindings.hidden = true
      scope.hidden = false
      if (hasVersion && !prompt.value) mode.value = 'edit'
      hasVersion = false
      return
    }
    pinned ??= snapshot()
    const version = /@[a-f0-9]{7,40}(?![a-z0-9_])/i.test(prompt.value)
    if (!hasVersion && version) mode.value = 'discuss'
    hasVersion = version
    timer = setTimeout(() => resolve(ticket), 180)
  }
  mode.onchange = refresh
  prompt.oninput = (e) => {
    bindings.hidden = true
    bindings.textContent = ''
    bindings.classList.remove('danger')
    refresh()
    if (!e.isComposing) suggest()
  }
  prompt.oncompositionend = suggest
  function label(ref, slides) {
    const idx = slides.findIndex((s) => s.id === ref.id)
    const now = idx < 0 ? ' 已刪除' : idx + 1 !== ref.page ? ' → #' + (idx + 1) : ''
    return '#' + ref.page + now + (idx < 0 ? '' : ' ' + heading(slides[idx]))
  }
  async function resolve(seq) {
    if (!pinned) return { pages: [], commits: [], historical: [] }
    try {
      const result = await api('/resolve', 'POST', {
        text: prompt.value,
        base_revision: pinned.revision,
      })
      if (seq !== ticket) return
      const { slides } = snapshot()
      const tags = result.pages.map((r) => label(r, slides))
      for (const r of result.historical)
        tags.push('@' + r.sha.slice(0, 8) + ' #' + r.page + '（歷史）')
      for (const sha of result.commits)
        if (!result.historical.some((r) => r.sha === sha)) tags.push('@' + sha.slice(0, 8))
      bindings.textContent = tags.join('、')
      bindings.hidden = !tags.length
      bindings.classList.remove('danger')
      scope.hidden = !!result.pages.length || (mode.value === 'discuss' && !!result.commits.length)
      return result
    } catch (err) {
      if (seq === ticket) {
        bindings.hidden = false
        bindings.textContent = err.message
        bindings.classList.add('danger')
      }
    }
  }
  return {
    refresh() {
      versions = null
      refresh()
    },
    history(items) {
      versions = items
    },
    async prepare(fallback) {
      close()
      clearTimeout(timer)
      const seq = ++ticket
      const resolved = await resolve(seq)
      if (!resolved || seq !== ticket) return
      const ids = resolved.pages.map((r) => r.id)
      const current = snapshot()
      if (
        pinned &&
        !ids.length &&
        !resolved.historical.length &&
        !resolved.commits.length &&
        /(?<![a-zA-Z0-9_/\\])[#@]/.test(prompt.value)
      )
        return say('請選取有效頁碼或版本，純文字請加反斜線')
      if (ids.some((id) => !current.slides.some((s) => s.id === id)))
        return say('頁面已刪除，請重新指定')
      const discussion = desktop.matches && mode.value === 'discuss'
      return {
        slide_ids: ids.length ? ids : discussion && resolved.commits.length ? [] : fallback,
        mode: desktop.matches ? mode.value : 'auto',
        base_revision: pinned?.revision ?? current.revision,
      }
    },
    clear() {
      prompt.value = ''
      mode.value = 'edit'
      refresh()
    },
    summary(cmd) {
      if (!desktop.matches) return ''
      const tags = (cmd.page_refs ?? []).map((ref) => label(ref, snapshot().slides))
      if (cmd.mode === 'discuss') tags.unshift('唯讀討論')
      if (cmd.planned_by) tags.unshift('由 Agent 排程')
      return tags.length ? '<small class="refs">' + esc(tags.join('、')) + '</small>' : ''
    },
    actions(sha) {
      if (!desktop.matches) return ''
      return (
        '<div class="row history-actions"><button data-version="' +
        sha +
        '" data-action="diff">查看差異</button><button data-version="' +
        sha +
        '" data-action="cite">引用至對話</button></div>'
      )
    },
  }
}
