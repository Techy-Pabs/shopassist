import { screen } from '@testing-library/react'

import { DEMO_NOTE, INTRO, SUGGESTIONS } from '../components/WelcomeScreen.jsx'

// The welcome screen, top to bottom, the same for guests and accounts: every
// element with its own text, as "tag: text". An exact match means one
// greeting (no greeting bubble), the demo note once, and exactly these chips.
export const WELCOME_OUTLINE = [
  'h3: Hello, how can we help?',
  `p: ${INTRO}`,
  `p: ${DEMO_NOTE}`,
  'span: Popular questions',
  ...SUGGESTIONS.map((label) => `button: ${label}`),
]

export async function welcomeOutline() {
  const heading = await screen.findByRole('heading', { name: 'Hello, how can we help?' })
  const welcome = heading.closest('div').parentElement
  const outline = [...welcome.querySelectorAll('*')]
    .filter((el) => el.children.length === 0 && el.textContent.trim())
    .map((el) => `${el.tagName.toLowerCase()}: ${el.textContent.trim()}`)
  return { welcome, outline }
}
