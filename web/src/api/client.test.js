import { SESSION_ENDED_MESSAGE, createApiClient } from './client.js'
import { fakeFetch } from '../test/fakeApi.js'

function client(routes, token = null) {
  const onSessionEnded = vi.fn()
  const fetch = fakeFetch(routes)
  const api = createApiClient({ baseUrl: 'http://api.test/', getToken: () => token, onSessionEnded, fetchImpl: fetch })
  return { api, fetch, onSessionEnded }
}

describe('API client', () => {
  it('returns data on success and adds the token when there is one', async () => {
    const { api, fetch } = client({ 'GET /auth/me': { status: 200, body: { email: 'a@example.com' } } }, 'tok')

    const result = await api.me()

    expect(result).toEqual({ ok: true, status: 200, data: { email: 'a@example.com' } })
    expect(fetch.mock.calls[0][0]).toBe('http://api.test/auth/me') // no double slash
    expect(fetch.mock.calls[0][1].headers.Authorization).toBe('Bearer tok')
  })

  it('never sends the token with sign in', async () => {
    const { api, fetch } = client({ 'POST /auth/login': { status: 200, body: { access_token: 'x' } } }, 'old-token')

    await api.login('a@example.com', 'password1')

    expect(fetch.mock.calls[0][1].headers.Authorization).toBeUndefined()
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({ email: 'a@example.com', password: 'password1' })
  })

  it('reads the wait from the Retry-After header (not the JSON body), with the reason and its code', async () => {
    const { api } = client({
      'POST /auth/guest': {
        status: 429, headers: { 'Retry-After': '3540' },
        body: { detail: 'Too many guest chats were started from your connection.', code: 'guest_create_limit_reached', retry_after: 5 },
      },
    })

    const result = await api.createGuest()

    expect(result).toMatchObject({ ok: false, kind: 'rate-limited', status: 429, code: 'guest_create_limit_reached', retryAfter: 3540 })
  })

  it('no Retry-After header means no known wait', async () => {
    const { api } = client({ 'POST /auth/guest': { status: 429, body: { detail: 'Slow down.', code: 'guest_create_limit_reached' } } })

    expect((await api.createGuest()).retryAfter).toBeNull()
  })

  it('a 401 on a call made with a token ends the session', async () => {
    const { api, onSessionEnded } = client({ 'GET /auth/me': { status: 401, body: { detail: 'Could not validate credentials' } } }, 'tok')

    const result = await api.me()

    expect(result).toMatchObject({ ok: false, kind: 'session-ended', message: SESSION_ENDED_MESSAGE })
    expect(onSessionEnded).toHaveBeenCalledOnce()
    expect(onSessionEnded).toHaveBeenCalledWith('tok')
  })

  it('a 401 without a token is just a wrong email or password', async () => {
    const { api, onSessionEnded } = client({ 'POST /auth/login': { status: 401, body: { detail: 'Incorrect email or password' } } })

    const result = await api.login('a@example.com', 'wrong-password')

    expect(result).toMatchObject({ ok: false, kind: 'unauthorized', message: 'Incorrect email or password' })
    expect(onSessionEnded).not.toHaveBeenCalled()
  })

  it("claiming a guest's chats sends the account's token given, not the session's, and the guest token in the body", async () => {
    const { api, fetch } = client({ 'POST /auth/claim-guest': { status: 200, body: { moved: 2 } } }, 'guest-token')

    const result = await api.claimGuest('account-token', 'guest-token')

    expect(result).toEqual({ ok: true, status: 200, data: { moved: 2 } })
    expect(fetch.mock.calls[0][1].headers.Authorization).toBe('Bearer account-token')
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({ guest_token: 'guest-token' })
  })

  it("a 401 from claiming a guest's chats is about the guest token: it never ends the session", async () => {
    // Even when the account's token is already the session's
    const { api, onSessionEnded } = client({
      'POST /auth/claim-guest': { status: 401, body: { detail: "That guest chat can't be moved to your account.", code: 'guest_token_invalid' } },
    }, 'account-token')

    const result = await api.claimGuest('account-token', 'guest-token')

    expect(result).toMatchObject({ ok: false, kind: 'unauthorized', status: 401, code: 'guest_token_invalid' })
    expect(onSessionEnded).not.toHaveBeenCalled()
  })

  it('turns 422 details into messages per field', async () => {
    const { api } = client({
      'POST /auth/register': {
        status: 422,
        body: { detail: [
          { loc: ['body', 'email'], msg: 'value is not a valid email address: An email address must have an @-sign.' },
          { loc: ['body', 'password'], msg: 'String should have at least 8 characters' },
          { loc: ['body', 'password'], msg: 'A second message for the same field' },
        ] },
      },
    })

    const result = await api.register('nope', 'short')

    expect(result.kind).toBe('validation')
    expect(result.fieldErrors).toEqual({
      email: 'Value is not a valid email address: An email address must have an @-sign.',
      password: 'String should have at least 8 characters',
    })
  })

  it('removes pydantic\'s "Value error, " prefix', async () => {
    const { api } = client({ 'POST /auth/login': { status: 422, body: { detail: [{ loc: ['body', 'email'], msg: 'Value error, something odd' }] } } })

    expect((await api.login('x', 'y')).fieldErrors.email).toBe('Something odd')
  })

  it('a 422 with one message keeps it (an upload with no text, say)', async () => {
    const { api } = client({ 'POST /admin/knowledge/documents': { status: 422, body: { detail: 'No text could be extracted from this file.' } } }, 'tok')

    expect(await api.request('POST', '/admin/knowledge/documents', { form: new FormData() }))
      .toMatchObject({ kind: 'validation', message: 'No text could be extracted from this file.', fieldErrors: {} })
  })

  it('sends a FormData as it is, letting the browser set its Content-Type', async () => {
    const { api, fetch } = client({ 'POST /admin/knowledge/documents': { status: 201, body: { id: 1 } } }, 'tok')
    const form = new FormData()
    form.append('file', new File(['# Hello'], 'hello.md', { type: 'text/markdown' }))

    await api.request('POST', '/admin/knowledge/documents', { form })

    const init = fetch.mock.calls[0][1]
    expect(init.body).toBe(form)
    expect(init.headers['Content-Type']).toBeUndefined()
    expect(init.headers.Authorization).toBe('Bearer tok')
  })

  it('a 502 is "unavailable" with the server message', async () => {
    const { api } = client({ 'GET /auth/me': { status: 502, body: { detail: 'The assistant is unavailable right now.' } } }, 'tok')

    expect(await api.me()).toMatchObject({ kind: 'unavailable', message: 'The assistant is unavailable right now.' })
  })

  it('no response at all is a network failure', async () => {
    const { api } = client({ 'GET /health': () => new TypeError('Failed to fetch') })

    const result = await api.health()

    expect(result).toMatchObject({ ok: false, kind: 'network', status: 0 })
    expect(result.message).toMatch(/couldn't reach/)
  })

  it('other errors keep the server message', async () => {
    const { api } = client({ 'POST /auth/register': { status: 400, body: { detail: 'Email already registered' } } })

    expect(await api.register('a@example.com', 'password1')).toMatchObject({ kind: 'error', status: 400, message: 'Email already registered' })
  })
})
