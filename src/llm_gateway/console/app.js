const $ = selector => document.querySelector(selector)
const all = selector => document.querySelectorAll(selector)
const filters = [$('#provider'), $('#status')]
function filterRows() {
  let count = 0
  for (const row of all('tbody tr')) {
    row.hidden = filters.some((field, index) =>
      field.value !== 'All' && field.value !== row.cells[index + 2].textContent)
    if (!row.hidden) count++
  }
  $('#empty').hidden = count > 0
}
filters.forEach(field => field.onchange = filterRows)

function theme(name) {
  if (!['mint', 'indigo', 'amber'].includes(name)) name = 'mint'
  document.documentElement.dataset.theme = name
  all('.themes button').forEach(button =>
    button.setAttribute('aria-pressed', String(button.dataset.theme === name)))
  try { localStorage.setItem('gateway-theme', name) } catch {}
}
let initial = 'mint'
try { initial = localStorage.getItem('gateway-theme') || initial } catch {}
theme(initial)
all('.themes button').forEach(button => button.onclick = () => theme(button.dataset.theme))
$('#newKey').onclick = () => $('dialog').showModal()

async function runChecks() {
  $('#check').disabled = true
  await Promise.all(['live','ready'].map(async id => {
    const target = document.getElementById(id)
    target.textContent = 'Checking…'
    try {
      const response = await fetch('/health/' + id, {cache:'no-store',signal:AbortSignal.timeout(8000)})
      const result = await response.json()
      if (!response.ok) throw Error()
      target.textContent = id === 'live' ? 'Online' : 'Ready · ' + result.revision
    } catch { target.textContent = 'Unavailable' }
  }))
  $('#check').disabled = false
}
$('#check').onclick = runChecks
function navigate() {
  const links = Array.from(all('nav a'))
  const current = links.find(link => link.hash === location.hash) || links[0]
  const view = current.hash.slice(1)
  links.forEach(link => link.removeAttribute('aria-current'))
  current.setAttribute('aria-current', 'page')
  all('[data-view]').forEach(el => el.hidden = !el.dataset.view.split(' ').includes(view))
  $('h1').textContent = current.textContent
  document.title = current.textContent + ' · LLM Gateway'
  $('#subtitle').textContent = ({
    services:'Live gateway status', settings:'Appearance on this device',
    keys:'Application access', evals:'Evaluation workspace'
  })[view] || 'Sample data · last 24 hours'
  $('#newKey').hidden = !['overview','keys'].includes(view)
  if (view === 'services') runChecks()
  if (view === 'overview') {
    filters.forEach(field => field.selectedIndex = 0)
    filterRows()
  }
}
window.addEventListener('hashchange', navigate)
navigate()
