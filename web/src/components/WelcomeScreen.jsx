import { useId } from 'react'

// The one greeting, under the heading: what the assistant can help with
export const INTRO = 'I can help with delivery, returns, sizing, fabrics and payment.'
// Says up front that this is a demo, once, in the panel only
export const DEMO_NOTE = 'This is a demo store with a limited knowledge base.'
// Each one answerable from the knowledge base. No order questions: the
// assistant can't look up orders (knowledge/orders-and-tracking.md).
export const SUGGESTIONS = [
  'Delivery to my state',
  'How do returns work?',
  'Help me find my size',
  'Can I pay on delivery?',
]

// The start of a new conversation, the same for guests and accounts:
// heading, what it can help with, the demo note, popular questions (the
// input follows, in ChatView). Each chip sends exactly its label.
// notice: a line above it (for example that an earlier guest chat has ended).
export default function WelcomeScreen({ onSuggestion, disabled, notice = null }) {
  const labelId = useId()
  return (
    <div className="flex flex-col gap-6 px-4 pb-4 pt-8 sm:gap-4 sm:px-3 sm:pb-1 sm:pt-4">
      {notice && <p role="status" className="m-0 px-2 text-body-small font-semibold text-ink">{notice}</p>}
      <div className="flex flex-col gap-2 px-2">
        <h3 className="m-0 font-serif text-heading-welcome text-ink sm:text-heading">Hello, how can we help?</h3>
        <p className="m-0 text-body text-ink">{INTRO}</p>
        <p className="m-0 text-caption text-ink-muted">{DEMO_NOTE}</p>
      </div>
      <div className="flex flex-col gap-3 px-2 sm:gap-2">
        <span id={labelId} className="text-label text-ink-muted">
          Popular questions
        </span>
        <div role="group" aria-labelledby={labelId} className="flex flex-wrap gap-2">
          {SUGGESTIONS.map((label) => (
            <button
              key={label}
              type="button"
              disabled={disabled}
              onClick={() => onSuggestion(label)}
              className="min-h-control cursor-pointer rounded-pill border-0 bg-indigo-tint px-4 font-sans text-label text-ink disabled:cursor-default sm:px-3"
            >
              {label}
            </button>
          ))}
        </div>
      </div>
    </div>
  )
}
