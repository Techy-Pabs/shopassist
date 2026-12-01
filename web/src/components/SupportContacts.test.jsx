import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import App from '../App.jsx'
import { store, whatsappFrom } from '../config/store.js'
import { fakeFetch } from '../test/fakeApi.js'
import { launcherButton } from '../test/launcher.js'
import UnavailableCard from './UnavailableCard.jsx'
import WakingScreen from './WakingScreen.jsx'

// Ways to reach a person: email always; WhatsApp only when
// VITE_WHATSAPP_NUMBER is set (it isn't in the tests)

describe('the WhatsApp number setting', () => {
  it.each([undefined, '', '   ', 'none'])('%j means no number', (value) => {
    expect(whatsappFrom(value)).toBeNull()
  })

  it('a number is shown as typed and linked to wa.me with its digits', () => {
    expect(whatsappFrom(' +234 801 234 5678 ')).toEqual({ number: '+234 801 234 5678', url: 'https://wa.me/2348012345678' })
  })

  it('is unset in the tests, so no number is made up', () => {
    expect(store.whatsapp).toBeNull()
  })
})

async function openSignIn() {
  // Guest chat answers "off", so the panel shows the sign in form
  const user = userEvent.setup()
  render(<App fetchImpl={fakeFetch({})} />)
  await user.click(launcherButton())
  await waitFor(() => expect(screen.queryByText('Starting the chat…')).not.toBeInTheDocument())
  return screen.getByText(/Prefer a person\?/).closest('form')
}

describe('without a WhatsApp number', () => {
  it('the sign in screen offers email only', async () => {
    const form = await openSignIn()

    expect(form).toHaveTextContent('Email support@loomandlane.example, Monday to Saturday, 9am to 6pm.')
    expect(form).not.toHaveTextContent(/WhatsApp/)
  })

  it('the site footer shows the email and no number', () => {
    render(<App fetchImpl={fakeFetch({})} />)
    const footer = screen.getByRole('contentinfo')

    expect(within(footer).getByRole('link', { name: 'support@loomandlane.example' })).toBeInTheDocument()
    expect(footer).not.toHaveTextContent(/WhatsApp/)
  })
})

describe('the error card and the waking screen', () => {
  const saved = store.whatsapp
  afterEach(() => {
    store.whatsapp = saved
  })

  it('without a number: the card offers email only', () => {
    render(<UnavailableCard onRetry={() => {}} />)
    const card = screen.getByRole('alert')

    expect(within(card).getAllByRole('link').map((link) => link.textContent)).toEqual(['Email us'])
    expect(card).not.toHaveTextContent(/WhatsApp|\+234/)
  })

  it('with a number: the card offers email and WhatsApp', () => {
    store.whatsapp = whatsappFrom('+234 801 234 5678')
    render(<UnavailableCard onRetry={() => {}} />)

    expect(screen.getByRole('link', { name: 'Email us' })).toHaveAttribute('href', 'mailto:support@loomandlane.example')
    expect(screen.getByRole('link', { name: 'WhatsApp us' })).toHaveAttribute('href', 'https://wa.me/2348012345678')
  })

  it('the waking screen shows the number only when it is set', () => {
    const { unmount } = render(<WakingScreen elapsed={5} total={90} />)
    expect(screen.getByText(/In a hurry\?/)).toHaveTextContent('In a hurry? Email support@loomandlane.example.')
    unmount()

    store.whatsapp = whatsappFrom('+234 801 234 5678')
    render(<WakingScreen elapsed={5} total={90} />)
    expect(screen.getByText(/In a hurry\?/)).toHaveTextContent('In a hurry? Email support@loomandlane.example or WhatsApp +234 801 234 5678.')
  })
})

describe('with a WhatsApp number', () => {
  const saved = store.whatsapp
  beforeEach(() => {
    store.whatsapp = whatsappFrom('+234 801 234 5678')
  })
  afterEach(() => {
    store.whatsapp = saved
  })

  it('the sign in screen offers it as a link, after the email', async () => {
    const form = await openSignIn()

    expect(form).toHaveTextContent('Email support@loomandlane.example or WhatsApp +234 801 234 5678, Monday to Saturday, 9am to 6pm.')
    expect(within(form).getByRole('link', { name: '+234 801 234 5678' })).toHaveAttribute('href', 'https://wa.me/2348012345678')
  })

  it('the site footer shows it as a link', () => {
    render(<App fetchImpl={fakeFetch({})} />)

    expect(within(screen.getByRole('contentinfo')).getByRole('link', { name: 'WhatsApp +234 801 234 5678' }))
      .toHaveAttribute('href', 'https://wa.me/2348012345678')
  })
})
