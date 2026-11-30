// How long to wait, in plain words, from a Retry-After in seconds:
// "in about 10 minutes", "in about an hour"
export function waitInWords(seconds) {
  if (seconds == null) return 'later'
  if (seconds < 90) return 'in a minute or so'
  const minutes = Math.round(seconds / 60)
  if (minutes < 50) return `in about ${minutes} minutes`
  const hours = Math.round(seconds / 3600)
  return hours <= 1 ? 'in about an hour' : `in about ${hours} hours`
}

// The API's limits on signing in and creating accounts
const ACCOUNT_LIMIT_CODES = ['login_rate_limited', 'register_rate_limited']

// "Too many attempts. Try again in about 10 minutes." for a failed sign in
// or sign up that hit one of those limits; null for any other failure. The
// same words whichever limit it was, so they say nothing about the account.
export function accountLimitMessage({ code, retryAfter }) {
  if (!ACCOUNT_LIMIT_CODES.includes(code)) return null
  return `Too many attempts. Try again ${waitInWords(retryAfter)}.`
}
