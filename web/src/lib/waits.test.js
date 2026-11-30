import { accountLimitMessage, waitInWords } from './waits.js'

describe('the wait, in words', () => {
  it.each([
    [30, 'in a minute or so'],
    [600, 'in about 10 minutes'],
    [3540, 'in about an hour'],
    [3600, 'in about an hour'],
    [7200, 'in about 2 hours'],
    [null, 'later'],
  ])('%s seconds: "%s"', (seconds, words) => {
    expect(waitInWords(seconds)).toBe(words)
  })
})

describe('the sign in and sign up limits, in words', () => {
  it.each(['login_rate_limited', 'register_rate_limited'])('%s gives the wait from Retry-After', (code) => {
    expect(accountLimitMessage({ code, retryAfter: 600 })).toBe('Too many attempts. Try again in about 10 minutes.')
  })

  it('without Retry-After, "later"', () => {
    expect(accountLimitMessage({ code: 'login_rate_limited', retryAfter: null })).toBe('Too many attempts. Try again later.')
  })

  it('any other failure is left to its own message', () => {
    expect(accountLimitMessage({ code: 'guest_create_limit_reached', retryAfter: 600 })).toBeNull()
    expect(accountLimitMessage({ code: null, retryAfter: null })).toBeNull()
  })
})
