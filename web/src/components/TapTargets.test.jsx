import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import App from '../App.jsx'
import { fakeFetch } from '../test/fakeApi.js'
import { launcherButton } from '../test/launcher.js'
import { setMobile } from '../test/setup.js'

// jsdom has no layout, so this checks the size classes: every button and
// link in the panel is at least the control size (44px, the "control"
// token), tall and wide, or is an inline link with the tap-target area.
const TALL = /(^|\s)(min-h|h|size)-control(-lg|-xl)?(\s|$)/
const WIDE = /(^|\s)(min-w|w|size)-control(-lg|-xl)?(\s|$)/
const TAP_TARGET = /(^|\s)tap-target(\s|$)/
const AT_LEAST = 44 // px: the control token, checked below

function tooSmall(container) {
  return [...container.querySelectorAll('button, a[href], [role="tab"]')]
    .filter((el) => {
      const cls = el.getAttribute('class') ?? ''
      if (TAP_TARGET.test(cls)) return false
      // A button with words is wider than 44px; icon-only and one-word ones need the width too
      const short = el.textContent.trim().length <= 6
      return !TALL.test(cls) || (short && !WIDE.test(cls))
    })
    .map((el) => el.getAttribute('aria-label') || el.textContent.trim() || el.outerHTML.slice(0, 60))
}

const TOKEN_KEY = 'loomlane.token'
const ME = { status: 200, body: { id: 1, email: 'ada@example.com', role: 'customer' } }
const now = () => new Date().toISOString()

beforeEach(() => setMobile(true))

it('the control token is 44px', async () => {
  const { buildTheme, loadAdminTokens, loadTokens } = await import('../../tokens.theme.cjs')
  const theme = buildTheme(loadTokens(), loadAdminTokens())
  expect(Number.parseInt(theme.minHeight.control, 10)).toBe(AT_LEAST)
})

it('on the sign in screen', async () => {
  const user = userEvent.setup()
  render(<App fetchImpl={fakeFetch({})} />)
  await user.click(launcherButton())
  await screen.findByLabelText('Email')

  expect(tooSmall(screen.getByRole('dialog'))).toEqual([])
})

it('on the welcome screen, with the history button', async () => {
  window.sessionStorage.setItem(TOKEN_KEY, 'token-123')
  const user = userEvent.setup()
  render(<App fetchImpl={fakeFetch({ 'GET /auth/me': ME })} />)
  await user.click(launcherButton())
  await screen.findByRole('group', { name: 'Popular questions' })

  expect(tooSmall(screen.getByRole('dialog'))).toEqual([])
})

it('with a failed question (Retry) and the unavailable card', async () => {
  window.sessionStorage.setItem(TOKEN_KEY, 'token-123')
  const user = userEvent.setup()
  render(<App fetchImpl={fakeFetch({
    'GET /auth/me': ME,
    'POST /conversations': { status: 201, body: { id: 42, title: null, created_at: now() } },
    'POST /conversations/42/messages': { status: 502, body: { detail: 'The assistant is unavailable right now.', message_id: 7 } },
  })} />)
  await user.click(launcherButton())
  await user.type(await screen.findByRole('textbox', { name: 'Your question' }), 'Do you deliver to Kano?')
  await user.click(screen.getByRole('button', { name: 'Send' }))
  await screen.findByRole('button', { name: 'Retry' })

  expect(tooSmall(screen.getByRole('dialog'))).toEqual([])
})

it('while the API wakes', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  try {
    window.sessionStorage.setItem(TOKEN_KEY, 'token-123')
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    render(<App fetchImpl={fakeFetch({ 'GET /auth/me': ME, 'GET /health': () => new Promise(() => {}) })} />)
    await user.click(launcherButton())
    await act(async () => vi.advanceTimersByTime(3_000))
    await waitFor(() => expect(screen.getByRole('heading', { name: 'Getting the assistant ready' })).toBeInTheDocument())

    expect(tooSmall(screen.getByRole('dialog'))).toEqual([])
  } finally {
    vi.useRealTimers()
  }
})

it('the history button has a visible "History" label inside its accessible name', async () => {
  window.sessionStorage.setItem(TOKEN_KEY, 'token-123')
  const user = userEvent.setup()
  render(<App fetchImpl={fakeFetch({ 'GET /auth/me': ME })} />)
  await user.click(launcherButton())

  const history = await screen.findByRole('button', { name: 'Conversation history' })
  expect(history).toHaveTextContent(/^History$/)
  expect(within(history).getByText('History')).toBeVisible()
  // Label in name (WCAG 2.5.3): the visible word is part of what's announced
  expect(history.getAttribute('aria-label').toLowerCase()).toContain('history')
})
