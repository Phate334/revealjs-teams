import { el, esc, say } from './teams.js'

export function createMentions({ api, prompt, heading, snapshot }) {
  const desktop = matchMedia('(min-width: 761px)')
  const menu = el('suggestions'),
    bindings = el('bindings'),
    mode = el('mode')
  let pinned,
    timer,
    ticket = 0,
    selected = 0,
    choices = [],
    token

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
  el('insertPage').onclick = () => append('#')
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
    const match = left.match(/(?<![a-zA-Z0-9_/\\])#([^\s#，。！？、]*)$/u)
    if (!match || !pinned.slides.length) return
    const start = end - match[0].length
    const query = match[1].toLowerCase()
    choices = pinned.slides.map((slide, i) => ({ tag: '#' + (i + 1), title: heading(slide) }))
    choices.push({ tag: '#all', title: '全部頁面' })
    const tag = '#' + query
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
    if (!prompt.value.includes('#')) {
      pinned = null
      bindings.hidden = true
      return
    }
    pinned ??= snapshot()
    timer = setTimeout(() => resolve(ticket), 180)
  }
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
    if (!pinned) return { pages: [] }
    try {
      const result = await api('/resolve', 'POST', {
        text: prompt.value,
        base_revision: pinned.revision,
      })
      if (seq !== ticket) return
      const { slides } = snapshot()
      const tags = result.pages.map((r) => label(r, slides))
      bindings.textContent = tags.join('、')
      bindings.hidden = !tags.length
      bindings.classList.remove('danger')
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
    refresh,
    async prepare() {
      close()
      clearTimeout(timer)
      const seq = ++ticket
      const resolved = await resolve(seq)
      if (!resolved || seq !== ticket) return
      const ids = resolved.pages.map((r) => r.id)
      const current = snapshot()
      if (ids.some((id) => !current.slides.some((s) => s.id === id)))
        return say('頁面已刪除，請重新指定')
      return {
        mode: mode.value,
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
      const tags = cmd.page_refs.map((ref) => label(ref, snapshot().slides))
      if (cmd.mode === 'discuss') tags.unshift('唯讀討論')
      if (cmd.planned_by) tags.unshift('由 Agent 排程')
      return tags.length ? '<small class="refs">' + esc(tags.join('、')) + '</small>' : ''
    },
  }
}
