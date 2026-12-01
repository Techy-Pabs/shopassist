import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import App from '../App.jsx'
import { authHeader, callsTo, deferred, fakeFetch } from '../test/fakeApi.js'
import { launcherButton } from '../test/launcher.js'
import { WELCOME_OUTLINE, welcomeOutline } from '../test/welcome.js'

const TOKEN_KEY = 'loomlane.token'
const GUEST_KEY = 'loomlane.guest'
const CONVERSATION_KEY = 'loomlane.conversationId'

const GUEST_CREATED = { status: 201, body: { access_token: 'guest-token', token_type: 'bearer' } }
const guestMe = (questionsLeft = 10) => ({
  status: 200,
  body: { id: 5, email: null, role: 'customer', is_guest: true, questions_left: questionsLeft, question_limit: 10, created_at: '2026-11-09T09:00:00Z' },
})
const ACCOUNT_ME = { status: 200, body: { id: 6, email: 'ada@example.com', role: 'customer', is_guest: false, questions_left: null, question_limit: null } }
const REPLY = { status: 201, body: { id: 2, role: 'assistant', content: 'Pickup in Lekki is free.', created_at: new Date().toISOString() } }
const refused = (code, detail, headers = {}) => ({ status: 429, body: { detail, code }, headers })
const LIMIT = refused('guest_limit_reached', "You've used your 10 guest questions. Create a free account or sign in to keep chatting.")
const DAILY = refused('guest_daily_limit_reached', 'Guest chat is busy today. Sign in or create a free account to keep going, or try again tomorrow.', { 'Retry-After': '7200' })

// A guest chat that starts and answers, unless a test changes a reply
function guestRoutes(overrides = {}) {
  return {
    'POST /auth/guest': GUEST_CREATED,
    'GET /auth/me': guestMe(),
    'POST /conversations': { status: 201, body: { id: 1, title: null } },
    'POST /conversations/1/messages': REPLY,
    ...overrides,
  }
}

function setup(routes = guestRoutes()) {
  const fetch = fakeFetch(routes)
  const user = userEvent.setup()
  render(<App fetchImpl={fetch} />)
  return { fetch, user }
}

const panel = () => screen.getByRole('dialog', { name: 'Loom & Lane' })
const input = () => screen.getByRole('textbox', { name: 'Your question' })

async function openAsGuest(user) {
  await user.click(launcherButton())
  return screen.findByRole('heading', { name: 'Hello, how can we help?' })
}

async function ask(user, text = 'Is pickup free in Lekki?') {
  await user.type(input(), text)
  await user.click(screen.getByRole('button', { name: 'Send' }))
}

describe('starting as a guest', () => {
  it('opening the chat starts a guest straight away, with no sign in', async () => {
    const { fetch, user } = setup()

    await openAsGuest(user)

    expect(callsTo(fetch, 'POST', '/auth/guest')).toHaveLength(1)
    expect(authHeader(callsTo(fetch, 'POST', '/auth/guest')[0])).toBeUndefined() // no token to send yet
    expect(window.sessionStorage.getItem(TOKEN_KEY)).toBe('guest-token')
    expect(window.sessionStorage.getItem(GUEST_KEY)).toBe('1') // stored like a customer's, marked as a guest's
    expect(screen.queryByLabelText('Email')).not.toBeInTheDocument()
    await waitFor(() => expect(input()).toHaveFocus())
  })

  it("shows the same welcome as an account's, in the same order, with one greeting", async () => {
    const { user } = setup()
    await openAsGuest(user)

    const { welcome, outline } = await welcomeOutline()
    expect(outline).toEqual(WELCOME_OUTLINE)
    expect(welcome.compareDocumentPosition(input()) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(within(panel()).getAllByText(/limited knowledge base/)).toHaveLength(1)
  })

  it('a guest who signs in sees exactly the same welcome', async () => {
    let me = guestMe()
    const { user } = setup(guestRoutes({
      'GET /auth/me': () => me,
      'POST /auth/login': { status: 200, body: { access_token: 'account-token', token_type: 'bearer' } },
      'POST /auth/claim-guest': { status: 200, body: { moved: 0 } },
    }))
    await openAsGuest(user)
    const asGuest = (await welcomeOutline()).outline

    await user.click(screen.getByRole('button', { name: 'Sign in to save your chats' }))
    me = { status: 200, body: { id: 6, email: 'ada@example.com', role: 'customer', is_guest: false, questions_left: null, question_limit: null } }
    await user.type(screen.getByLabelText('Email'), 'ada@example.com')
    await user.type(screen.getByLabelText('Password'), 'password123')
    await user.click(screen.getByRole('button', { name: 'Sign in and start chatting' }))
    await screen.findByRole('button', { name: 'Conversation history' })

    expect((await welcomeOutline()).outline).toEqual(asGuest)
  })

  it('the footer shows the questions left and a way to sign in; guests have no history or sign out', async () => {
    const { user } = setup()
    await openAsGuest(user)

    await waitFor(() => expect(panel()).toHaveTextContent('Guest chat · 10 questions left'))
    expect(within(panel()).getByRole('button', { name: 'Sign in to save your chats' })).toBeInTheDocument()
    expect(within(panel()).queryByRole('button', { name: 'Sign out' })).not.toBeInTheDocument()
    expect(within(panel()).queryByRole('button', { name: 'Conversation history' })).not.toBeInTheDocument()
  })

  it('a guest token from earlier in the tab is used again, not a new guest', async () => {
    window.sessionStorage.setItem(TOKEN_KEY, 'guest-token')
    window.sessionStorage.setItem(GUEST_KEY, '1')
    const { fetch, user } = setup(guestRoutes({ 'GET /auth/me': guestMe(4) }))

    await openAsGuest(user)

    expect(callsTo(fetch, 'POST', '/auth/guest')).toHaveLength(0)
    await waitFor(() => expect(panel()).toHaveTextContent('Guest chat · 4 questions left'))
  })
})

describe('questions left', () => {
  it('counts down after each question', async () => {
    let left = 10
    const { user } = setup(guestRoutes({ 'GET /auth/me': () => guestMe(left) }))
    await openAsGuest(user)
    await waitFor(() => expect(panel()).toHaveTextContent('10 questions left'))

    left = 9
    await ask(user)

    expect(await screen.findByText('Pickup in Lekki is free.')).toBeInTheDocument()
    await waitFor(() => expect(panel()).toHaveTextContent('Guest chat · 9 questions left'))
  })

  it('says "1 question left"', async () => {
    const { user } = setup(guestRoutes({ 'GET /auth/me': guestMe(1) }))
    await openAsGuest(user)

    await waitFor(() => expect(panel()).toHaveTextContent('Guest chat · 1 question left'))
  })

  it("a reply that failed still used the question (it was saved)", async () => {
    let left = 10
    const { user } = setup(guestRoutes({
      'GET /auth/me': () => guestMe(left),
      'POST /conversations/1/messages': { status: 502, body: { detail: 'The assistant is unavailable right now.' } },
    }))
    await openAsGuest(user)

    left = 9
    await ask(user)

    expect(await screen.findByRole('button', { name: 'Retry' })).toBeInTheDocument()
    await waitFor(() => expect(panel()).toHaveTextContent('9 questions left'))
  })
})

describe('the limits', () => {
  it("the 11th question: \"You've used your 10 guest questions\", the box disabled, an account offered", async () => {
    const { user } = setup(guestRoutes({ 'POST /conversations/1/messages': LIMIT }))
    await openAsGuest(user)

    await ask(user, 'One more?')

    const limit = await screen.findByText("You've used your 10 guest questions")
    expect(limit.closest('[role="status"]')).toHaveTextContent('Create a free account to keep chatting and save your conversations')
    expect(screen.queryByText('One more?')).not.toBeInTheDocument() // not saved, so no bubble
    expect(input()).toBeDisabled()
    expect(input()).toHaveAttribute('placeholder', 'Sign in to ask more questions')
    expect(screen.getByRole('button', { name: 'Send, unavailable' })).toBeDisabled()
    // Focus was in the box, now disabled: it moves to the card
    expect(screen.getByRole('button', { name: 'Create a free account' })).toHaveFocus()
    expect(panel()).toHaveTextContent('Guest chat · 0 questions left')
    expect(panel()).toHaveTextContent('Or email support@loomandlane.example')
  })

  it('when the last question is answered, the card appears and takes focus from the disabled box', async () => {
    let left = 1
    const { user } = setup(guestRoutes({ 'GET /auth/me': () => guestMe(left) }))
    await openAsGuest(user)
    await waitFor(() => expect(panel()).toHaveTextContent('1 question left'))

    left = 0
    await ask(user)

    expect(await screen.findByText('Pickup in Lekki is free.')).toBeInTheDocument()
    expect(await screen.findByText("You've used your 10 guest questions")).toBeInTheDocument()
    expect(input()).toBeDisabled()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Create a free account' })).toHaveFocus())
  })

  it('a guest who already used every question sees the card when the chat opens', async () => {
    window.sessionStorage.setItem(TOKEN_KEY, 'guest-token')
    window.sessionStorage.setItem(GUEST_KEY, '1')
    const { user } = setup(guestRoutes({ 'GET /auth/me': guestMe(0) }))

    await user.click(launcherButton())

    expect(await screen.findByText("You've used your 10 guest questions")).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Hello, how can we help?' })).not.toBeInTheDocument()
    expect(input()).toBeDisabled()
  })

  it('the daily guest limit: "Guest chat is busy today", with the questions the guest still has', async () => {
    const { user } = setup(guestRoutes({ 'POST /conversations/1/messages': DAILY, 'GET /auth/me': guestMe(7) }))
    await openAsGuest(user)

    await ask(user)

    const title = await screen.findByText('Guest chat is busy today')
    expect(title.closest('[role="status"]')).toHaveTextContent('Sign in or create a free account to keep going, or try again tomorrow.')
    expect(input()).toBeDisabled()
    expect(panel()).toHaveTextContent('Guest chat · 7 questions left')
  })

  it('sending too fast: a message under the box, and the question goes back into it', async () => {
    const { user } = setup(guestRoutes({
      'POST /conversations/1/messages': refused('guest_too_fast', "You're sending messages very quickly. Please wait a moment and try again.", { 'Retry-After': '20' }),
    }))
    await openAsGuest(user)

    await ask(user, 'Quick one')

    expect(await screen.findByText("You're sending messages very quickly. Please wait a moment and try again.")).toBeInTheDocument()
    expect(input()).toHaveValue('Quick one')
    expect(input()).toBeEnabled()
  })

  it("the card's buttons open create account and sign in", async () => {
    const { user } = setup(guestRoutes({ 'POST /conversations/1/messages': LIMIT }))
    await openAsGuest(user)
    await ask(user)

    await user.click(await screen.findByRole('button', { name: 'Create a free account' }))
    expect(screen.getByRole('tab', { name: 'Create account' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByLabelText('Email')).toHaveFocus()

    await user.click(screen.getByRole('button', { name: 'Back to the chat' }))
    await user.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(screen.getByRole('tab', { name: 'Sign in' })).toHaveAttribute('aria-selected', 'true')
  })
})

describe('signing in instead of a guest', () => {
  it('"Sign in to save your chats" opens sign in, and Back returns to the chat as it was', async () => {
    const { user } = setup()
    await openAsGuest(user)
    await ask(user)
    await screen.findByText('Pickup in Lekki is free.')

    await user.click(screen.getByRole('button', { name: 'Sign in to save your chats' }))
    expect(screen.getByRole('heading', { name: 'Sign in to chat' })).toBeInTheDocument()
    expect(screen.getByLabelText('Email')).toHaveFocus()

    await user.click(screen.getByRole('button', { name: 'Back to the chat' }))
    expect(screen.getByText('Pickup in Lekki is free.')).toBeVisible()
    expect(input()).toHaveFocus()
  })
})

const ACCOUNT_TOKEN = { status: 200, body: { access_token: 'account-token', token_type: 'bearer' } }
const MOVED = { status: 200, body: { moved: 1 } }
const GUEST_TOKEN_INVALID = { status: 401, body: { detail: "That guest chat can't be moved to your account.", code: 'guest_token_invalid' } }
// The guest's conversation, as the account loads it after the move
const GUEST_CONVERSATION = {
  status: 200,
  body: [
    { id: 1, role: 'user', content: 'Is pickup free in Lekki?', status: 'sent', created_at: new Date().toISOString() },
    { id: 2, role: 'assistant', content: 'Pickup in Lekki is free.', status: 'sent', sources: [], created_at: new Date().toISOString() },
  ],
}

// A guest who asked a question, then signs in (or creates an account)
async function chatThenSignIn(routes, { create = false } = {}) {
  let me = guestMe()
  const setupResult = setup(guestRoutes({
    'GET /auth/me': () => me,
    'POST /auth/login': ACCOUNT_TOKEN,
    'POST /auth/register': { status: 201, body: { id: 6, email: 'ada@example.com' } },
    ...routes,
  }))
  const { user } = setupResult
  await openAsGuest(user)
  await ask(user)
  await screen.findByText('Pickup in Lekki is free.')
  await user.click(screen.getByRole('button', { name: 'Sign in to save your chats' }))
  if (create) await user.click(screen.getByRole('tab', { name: 'Create account' }))

  me = ACCOUNT_ME
  await user.type(screen.getByLabelText('Email'), 'ada@example.com')
  await user.type(screen.getByLabelText('Password'), 'password123')
  await user.click(screen.getByRole('button', { name: create ? 'Create account and start chatting' : 'Sign in and start chatting' }))
  return setupResult
}

const claimCalls = (fetch) => callsTo(fetch, 'POST', '/auth/claim-guest')

async function expectSignedInWithFreshChat() {
  // The account's welcome, with its history and sign out
  expect(await screen.findByRole('heading', { name: 'Hello, how can we help?' })).toBeInTheDocument()
  expect(await screen.findByRole('button', { name: 'Conversation history' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Sign out' })).toBeInTheDocument()
  expect(screen.queryByText(/Guest chat/)).not.toBeInTheDocument()
  expect(screen.queryByText('Pickup in Lekki is free.')).not.toBeInTheDocument()
  // No error, and not signed out
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  expect(screen.queryByText('Your session ended. Please sign in again.')).not.toBeInTheDocument()
  expect(screen.queryByRole('heading', { name: 'Sign in to chat' })).not.toBeInTheDocument()
  expect(window.sessionStorage.getItem(TOKEN_KEY)).toBe('account-token')
  expect(window.sessionStorage.getItem(GUEST_KEY)).toBeNull()
  expect(window.sessionStorage.getItem(CONVERSATION_KEY)).toBeNull()
}

describe("keeping the guest's chat when signing in", () => {
  it("after signing in, the guest's chats move to the account and the open conversation reopens", async () => {
    const { fetch } = await chatThenSignIn({ 'POST /auth/claim-guest': MOVED, 'GET /conversations/1/messages': GUEST_CONVERSATION })

    // Carrying on where they were, now as the account
    expect(await screen.findByText('Pickup in Lekki is free.')).toBeVisible()
    expect(screen.getByText('Is pickup free in Lekki?')).toBeVisible()
    expect(screen.getByRole('button', { name: 'Conversation history' })).toBeInTheDocument()
    expect(screen.queryByText(/Guest chat/)).not.toBeInTheDocument()
    // Claimed once: with the account's token, and the guest's token as the proof
    expect(claimCalls(fetch)).toHaveLength(1)
    const [call] = claimCalls(fetch)
    expect(authHeader(call)).toBe('Bearer account-token')
    expect(JSON.parse(call[1].body)).toEqual({ guest_token: 'guest-token' })
    const loaded = callsTo(fetch, 'GET', '/conversations/1/messages')
    expect(loaded.length).toBeGreaterThan(0)
    expect(authHeader(loaded.at(-1))).toBe('Bearer account-token')
    // The guest token is gone; the conversation is kept
    expect(window.sessionStorage.getItem(TOKEN_KEY)).toBe('account-token')
    expect(window.sessionStorage.getItem(GUEST_KEY)).toBeNull()
    expect(window.sessionStorage.getItem(CONVERSATION_KEY)).toBe('1')
  })

  it("after creating an account, the guest's chats move to it too", async () => {
    const { fetch } = await chatThenSignIn(
      { 'POST /auth/claim-guest': MOVED, 'GET /conversations/1/messages': GUEST_CONVERSATION },
      { create: true },
    )

    expect(await screen.findByText('Pickup in Lekki is free.')).toBeVisible()
    expect(callsTo(fetch, 'POST', '/auth/register')).toHaveLength(1)
    expect(claimCalls(fetch)).toHaveLength(1)
    expect(authHeader(claimCalls(fetch)[0])).toBe('Bearer account-token')
    expect(window.sessionStorage.getItem(CONVERSATION_KEY)).toBe('1')
  })

  it('the form stays busy while the chats move over', async () => {
    const claim = deferred()
    const { fetch } = await chatThenSignIn({ 'POST /auth/claim-guest': () => claim.promise, 'GET /conversations/1/messages': GUEST_CONVERSATION })

    expect(await screen.findByRole('button', { name: 'Signing in…' })).toBeDisabled()
    // The account's chat doesn't open before the move: it would find the conversation isn't its own yet
    expect(callsTo(fetch, 'GET', '/conversations/1/messages')).toHaveLength(0)

    await act(async () => claim.resolve(MOVED))
    expect(await screen.findByText('Pickup in Lekki is free.')).toBeVisible()
  })

  it.each([
    ['the guest token is refused (401 guest_token_invalid)', GUEST_TOKEN_INVALID],
    ['too many claims (429)', refused('claim_guest_limit_reached', 'Too many attempts. Please try again in a minute.', { 'Retry-After': '30' })],
    ['the API gives no answer', () => new TypeError('Failed to fetch')],
    ['the API fails (500)', { status: 500, body: { detail: 'Internal Server Error' } }],
  ])('when the claim fails because %s, signing in still succeeds with a fresh chat and no error', async (_, reply) => {
    const { fetch } = await chatThenSignIn({ 'POST /auth/claim-guest': reply })

    await expectSignedInWithFreshChat()
    expect(claimCalls(fetch)).toHaveLength(1)
  })

  it("a 401 from the claim doesn't sign the account out: it carries on chatting", async () => {
    const { user, fetch } = await chatThenSignIn({
      'POST /auth/claim-guest': GUEST_TOKEN_INVALID,
      'POST /conversations': { status: 201, body: { id: 3, title: null } },
      'POST /conversations/3/messages': REPLY,
    })
    await expectSignedInWithFreshChat()

    await ask(user, 'Do you sell gift cards?')

    expect(await screen.findByText('Pickup in Lekki is free.')).toBeVisible()
    // The guest asked here first; this question is the account's
    expect(authHeader(callsTo(fetch, 'POST', '/conversations/3/messages').at(-1))).toBe('Bearer account-token')
  })

  it('when nothing moved (the guest was already claimed), it starts a fresh chat', async () => {
    await chatThenSignIn({ 'POST /auth/claim-guest': { status: 200, body: { moved: 0 } } })

    await expectSignedInWithFreshChat()
  })

  it('a question the guest was refused waits in the message box of the reopened chat', async () => {
    let me = guestMe()
    setup(guestRoutes({
      'POST /conversations/1/messages': LIMIT,
      'GET /auth/me': () => me,
      'POST /auth/login': ACCOUNT_TOKEN,
      'POST /auth/claim-guest': MOVED,
      'GET /conversations/1/messages': {
        status: 200, body: [{ id: 1, role: 'user', content: 'Is delivery free?', status: 'sent', created_at: new Date().toISOString() }],
      },
    }))
    const user = userEvent.setup()
    await openAsGuest(user)
    await ask(user, 'Do you sell gift cards?')
    await user.click(await screen.findByRole('button', { name: 'Sign in' }))
    me = ACCOUNT_ME
    await user.type(screen.getByLabelText('Email'), 'ada@example.com')
    await user.type(screen.getByLabelText('Password'), 'password123')
    await user.click(screen.getByRole('button', { name: 'Sign in and start chatting' }))

    expect(await screen.findByText('Is delivery free?')).toBeVisible()
    expect(screen.queryByText("You've used your 10 guest questions")).not.toBeInTheDocument()
    expect(input()).toBeEnabled()
    expect(input()).toHaveValue('Do you sell gift cards?')
  })

  it("a guest request that comes back 401 during the move (the guest is gone) doesn't spoil it", async () => {
    let me = guestMe()
    const pending = deferred()
    const claim = deferred()
    const { fetch } = setup(guestRoutes({
      'GET /auth/me': () => me,
      'POST /conversations/1/messages': () => pending.promise,
      'POST /auth/login': ACCOUNT_TOKEN,
      'POST /auth/claim-guest': () => claim.promise,
      'GET /conversations/1/messages': GUEST_CONVERSATION,
    }))
    const user = userEvent.setup()
    await openAsGuest(user)
    // A question still waiting for its reply when the guest signs in
    await ask(user)
    await user.click(screen.getByRole('button', { name: 'Sign in to save your chats' }))
    me = ACCOUNT_ME
    await user.type(screen.getByLabelText('Email'), 'ada@example.com')
    await user.type(screen.getByLabelText('Password'), 'password123')
    await user.click(screen.getByRole('button', { name: 'Sign in and start chatting' }))
    await waitFor(() => expect(claimCalls(fetch)).toHaveLength(1))

    // The move deleted the guest, so its waiting request is refused...
    await act(async () => pending.resolve({ status: 401, body: { detail: 'Could not validate credentials' } }))
    // ...and then the move finishes
    await act(async () => claim.resolve(MOVED))

    expect(await screen.findByText('Pickup in Lekki is free.')).toBeVisible()
    expect(screen.queryByText('Your earlier chat has ended, so this is a new one.')).not.toBeInTheDocument()
    expect(window.sessionStorage.getItem(TOKEN_KEY)).toBe('account-token')
    expect(window.sessionStorage.getItem(CONVERSATION_KEY)).toBe('1')
    expect(callsTo(fetch, 'POST', '/auth/guest')).toHaveLength(1) // no new guest started
  })

  it('a claim with no answer after 10 seconds: signing in goes ahead with a fresh chat and no guest token', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      let me = guestMe()
      const { fetch } = setup(guestRoutes({
        'GET /auth/me': () => me,
        'POST /auth/login': ACCOUNT_TOKEN,
        // Never answers; gives up when aborted, as a real fetch does
        'POST /auth/claim-guest': (init) => new Promise((_, reject) => {
          init.signal.addEventListener('abort', () => reject(new DOMException('The operation was aborted.', 'AbortError')))
        }),
      }))
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
      await openAsGuest(user)
      await ask(user)
      await screen.findByText('Pickup in Lekki is free.')
      await user.click(screen.getByRole('button', { name: 'Sign in to save your chats' }))
      me = ACCOUNT_ME
      await user.type(screen.getByLabelText('Email'), 'ada@example.com')
      await user.type(screen.getByLabelText('Password'), 'password123')
      await user.click(screen.getByRole('button', { name: 'Sign in and start chatting' }))
      await waitFor(() => expect(claimCalls(fetch)).toHaveLength(1))

      // Just under 10 seconds: still waiting for the move
      await act(async () => vi.advanceTimersByTime(9_000))
      expect(screen.getByRole('button', { name: 'Signing in…' })).toBeDisabled()
      expect(window.sessionStorage.getItem(GUEST_KEY)).toBe('1')

      await act(async () => vi.advanceTimersByTime(1_000))

      await expectSignedInWithFreshChat()
      expect(claimCalls(fetch)).toHaveLength(1)
    } finally {
      vi.useRealTimers()
    }
  })

  it('signing in with no guest token makes no claim', async () => {
    // Guest chat is off, so the chat opens on sign in, with no guest
    const fetch = fakeFetch({ 'POST /auth/login': ACCOUNT_TOKEN, 'GET /auth/me': ACCOUNT_ME })
    const user = userEvent.setup()
    render(<App fetchImpl={fetch} />)
    await user.click(launcherButton())
    await user.type(await screen.findByLabelText('Email'), 'ada@example.com')
    await user.type(screen.getByLabelText('Password'), 'password123')
    await user.click(screen.getByRole('button', { name: 'Sign in and start chatting' }))

    expect(await screen.findByRole('button', { name: 'Conversation history' })).toBeInTheDocument()
    expect(claimCalls(fetch)).toHaveLength(0)
    expect(window.sessionStorage.getItem(TOKEN_KEY)).toBe('account-token')
  })
})

describe('an expired guest token', () => {
  it('quietly starts a new guest when the chat opens, saying the earlier chat ended', async () => {
    window.sessionStorage.setItem(TOKEN_KEY, 'old-guest-token')
    window.sessionStorage.setItem(GUEST_KEY, '1')
    window.sessionStorage.setItem(CONVERSATION_KEY, '3')
    const { fetch, user } = setup(guestRoutes({
      'GET /auth/me': (init) => (init.headers.Authorization === 'Bearer old-guest-token' ? { status: 401, body: { detail: 'Could not validate credentials' } } : guestMe()),
      'GET /conversations/3/messages': { status: 401, body: { detail: 'Could not validate credentials' } },
    }))

    await user.click(launcherButton())

    expect(await screen.findByText('Your earlier chat has ended, so this is a new one.')).toBeInTheDocument()
    expect(callsTo(fetch, 'POST', '/auth/guest')).toHaveLength(1)
    expect(window.sessionStorage.getItem(TOKEN_KEY)).toBe('guest-token')
    expect(screen.queryByText('Your session ended. Please sign in again.')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Email')).not.toBeInTheDocument()
  })

  it('two requests refused with the expired token, one after the other, still start one new guest', async () => {
    window.sessionStorage.setItem(TOKEN_KEY, 'old-guest-token')
    window.sessionStorage.setItem(GUEST_KEY, '1')
    window.sessionStorage.setItem(CONVERSATION_KEY, '3')
    const late = deferred()
    const expired = { status: 401, body: { detail: 'Could not validate credentials' } }
    const { fetch, user } = setup(guestRoutes({
      'GET /auth/me': (init) => (init.headers.Authorization === 'Bearer old-guest-token' ? expired : guestMe()),
      // The old conversation's messages answer only after the guest has been replaced
      'GET /conversations/3/messages': () => late.promise,
    }))

    await user.click(launcherButton())
    expect(await screen.findByText('Your earlier chat has ended, so this is a new one.')).toBeInTheDocument()
    await act(async () => late.resolve(expired))

    expect(screen.queryByText('Your session ended. Please sign in again.')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Email')).not.toBeInTheDocument()
    expect(callsTo(fetch, 'POST', '/auth/guest')).toHaveLength(1)
    expect(window.sessionStorage.getItem(TOKEN_KEY)).toBe('guest-token')
  })

  it('a question sent with an expired token comes back in the new chat', async () => {
    let expired = false
    const { user } = setup(guestRoutes({
      'POST /conversations': () => (expired ? { status: 401, body: { detail: 'Could not validate credentials' } } : { status: 201, body: { id: 1 } }),
      'POST /auth/guest': () => ({ status: 201, body: { access_token: expired ? 'new-guest-token' : 'guest-token', token_type: 'bearer' } }),
    }))
    await openAsGuest(user)

    expired = true
    await ask(user, 'Still there?')

    expect(await screen.findByText('Your earlier chat has ended, so this is a new one.')).toBeInTheDocument()
    expect(input()).toHaveValue('Still there?')
  })
})

describe('when a guest chat is refused or fails', () => {
  const reason = () => screen.findByRole('heading', { name: "Guest chat isn't available" })
  const TOO_MANY = refused(
    'guest_create_limit_reached', 'Too many guest chats were started from your connection. Please try again later, or sign in.',
    { 'Retry-After': '3540' },
  )

  it('too many guest chats: the reason in plain language, then Sign in and Create an account', async () => {
    const { fetch, user } = setup(guestRoutes({ 'POST /auth/guest': TOO_MANY }))

    await user.click(launcherButton())

    expect(await reason()).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent(
      'Too many guest chats were started from your connection. Try again in about an hour.',
    )
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Create an account' })).toBeInTheDocument()
    // Not quietly the sign in form
    expect(screen.queryByLabelText('Email')).not.toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('heading', { name: "Guest chat isn't available" })).toHaveFocus())
    expect(callsTo(fetch, 'POST', '/auth/guest')).toHaveLength(1) // not tried again
    expect(window.sessionStorage.getItem(TOKEN_KEY)).toBeNull()
  })

  it('the buttons open sign in or create account, and Back returns to the reason', async () => {
    const { user } = setup(guestRoutes({ 'POST /auth/guest': TOO_MANY }))
    await user.click(launcherButton())
    await reason()

    await user.click(screen.getByRole('button', { name: 'Create an account' }))
    expect(screen.getByRole('tab', { name: 'Create account' })).toHaveAttribute('aria-selected', 'true')
    await waitFor(() => expect(screen.getByLabelText('Email')).toHaveFocus())

    await user.click(screen.getByRole('button', { name: 'Back' }))
    expect(await reason()).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(screen.getByRole('tab', { name: 'Sign in' })).toHaveAttribute('aria-selected', 'true')
  })

  it('signing in from there starts the chat', async () => {
    const { user } = setup(guestRoutes({
      'POST /auth/guest': TOO_MANY,
      'POST /auth/login': { status: 200, body: { access_token: 'account-token', token_type: 'bearer' } },
      'GET /auth/me': ACCOUNT_ME,
    }))
    await user.click(launcherButton())
    await user.click(await screen.findByRole('button', { name: 'Sign in' }))

    await user.type(screen.getByLabelText('Email'), 'ada@example.com')
    await user.type(screen.getByLabelText('Password'), 'password123')
    await user.click(screen.getByRole('button', { name: 'Sign in and start chatting' }))

    expect(await screen.findByRole('button', { name: 'Conversation history' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: "Guest chat isn't available" })).not.toBeInTheDocument()
  })

  it.each([
    ['guest chat is off', { status: 403, body: { detail: 'Guest chat is turned off.', code: 'guest_chat_disabled' } },
      'Chatting without an account is turned off right now.'],
    ['another refusal', { status: 500, body: { detail: 'Something went wrong. Please try again.' } },
      'Something went wrong. Please try again.'],
  ])('%s: its reason', async (_, reply, text) => {
    const { user } = setup(guestRoutes({ 'POST /auth/guest': reply }))

    await user.click(launcherButton())

    expect(await reason()).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent(text)
  })

  it("the API can't be reached: sign in, as before guests (there's no reason to show)", async () => {
    const { fetch, user } = setup(guestRoutes({ 'POST /auth/guest': new TypeError('Failed to fetch') }))

    await user.click(launcherButton())

    expect(await screen.findByRole('heading', { name: 'Sign in to chat' })).toBeInTheDocument()
    await waitFor(() => expect(screen.getByLabelText('Email')).toHaveFocus())
    expect(screen.queryByRole('button', { name: 'Back to the chat' })).not.toBeInTheDocument()
    expect(callsTo(fetch, 'POST', '/auth/guest')).toHaveLength(1)
  })

  it('guest chat turned off mid chat: the reason, and the question kept for after signing in', async () => {
    const { user } = setup(guestRoutes({
      'POST /conversations/1/messages': { status: 403, body: { detail: 'Guest chat is turned off.', code: 'guest_chat_disabled' } },
      'POST /auth/login': { status: 200, body: { access_token: 'account-token', token_type: 'bearer' } },
    }))
    await openAsGuest(user)

    await ask(user, 'Hello?')

    expect(await reason()).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('Chatting without an account is turned off right now.')
    expect(window.sessionStorage.getItem(TOKEN_KEY)).toBeNull()

    await user.click(screen.getByRole('button', { name: 'Sign in' }))
    await user.type(screen.getByLabelText('Email'), 'ada@example.com')
    await user.type(screen.getByLabelText('Password'), 'password123')
    await user.click(screen.getByRole('button', { name: 'Sign in and start chatting' }))
    expect(await screen.findByRole('textbox', { name: 'Your question' })).toHaveValue('Hello?')
  })

  it("an account's session ending still asks it to sign in again (no guest)", async () => {
    window.sessionStorage.setItem(TOKEN_KEY, 'account-token')
    const { fetch, user } = setup(guestRoutes({ 'GET /auth/me': { status: 401, body: { detail: 'Could not validate credentials' } } }))

    await user.click(launcherButton())

    expect(await screen.findByText('Your session ended. Please sign in again.')).toBeInTheDocument()
    expect(callsTo(fetch, 'POST', '/auth/guest')).toHaveLength(0)
  })
})

it("a guest's messages and the replies are plain text", async () => {
  const { user } = setup(guestRoutes({
    'POST /conversations/1/messages': { status: 201, body: { id: 2, role: 'assistant', content: '<img src=x onerror="window.hacked = true">', created_at: new Date().toISOString() } },
  }))
  await openAsGuest(user)

  await ask(user, '<script>window.hacked = true</script>')

  expect(await screen.findByText('<img src=x onerror="window.hacked = true">')).toBeInTheDocument()
  expect(screen.getByText('<script>window.hacked = true</script>')).toBeInTheDocument()
  expect(panel().querySelector('script, img')).toBeNull()
  expect(window.hacked).toBeUndefined()
})
