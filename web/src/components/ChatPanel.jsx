import { useEffect, useId, useRef, useState } from 'react'

import { useIsMobile } from '../hooks/useIsMobile.js'
import { GIVE_UP_AFTER, useWake } from '../hooks/useWake.js'
import { useSession } from '../session/SessionContext.jsx'
import ChatView from './ChatView.jsx'
import { loadConversationId, saveConversationId } from '../lib/conversationStore.js'
import HistoryList from './HistoryList.jsx'
import PanelHeader, { HistoryHeader } from './PanelHeader.jsx'
import GuestRefused from './GuestRefused.jsx'
import SignInForm from './SignInForm.jsx'
import WakingScreen from './WakingScreen.jsx'

// Opening the chat without a token starts a guest (POST /auth/guest), once
// the API is awake. If guest chat is off or the start fails, the session
// marks guests unavailable and the panel shows sign in instead.
function GuestStart() {
  const { api, startGuest } = useSession()
  const wake = useWake(api)
  const started = useRef(false)

  // Once the API is awake, or the wait has given up (the start then fails,
  // and sign in shows, as before guests)
  useEffect(() => {
    if (started.current || (wake.state !== 'ready' && wake.state !== 'unavailable')) return
    started.current = true
    startGuest()
  }, [wake.state, startGuest])

  if (wake.state === 'waking') return <WakingScreen elapsed={wake.elapsed} total={GIVE_UP_AFTER} />
  return (
    <p role="status" className="m-0 flex flex-1 items-center justify-center p-8 text-body text-ink-muted">
      Starting the chat…
    </p>
  )
}

// The header's subtitle: the same in every state (signed out, waking,
// typing, unavailable), so it never promises "replies in seconds" when the
// API is waking or down. What the chat is doing shows in the chat itself.
export const SUBTITLE = 'AI assistant'

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

// The chat panel: full screen and modal below the mobile breakpoint, a
// floating non-modal panel above it. Escape closes it.
export default function ChatPanel({ onClose }) {
  const { isSignedIn, isGuest, hasAccount, notice, guest, refreshUsage, api, token } = useSession()
  // A guest who chose to sign in or create an account: "sign-in" or "create"
  const [signInMode, setSignInMode] = useState(null)
  // That form's email field (the guest's chat stays mounted, hidden, with its own input)
  const signInRef = useRef(null)
  const isMobile = useIsMobile()
  const titleId = useId()
  const panelRef = useRef(null)
  // The first field to focus: the email (signed out) or the question input
  const focusRef = useRef(null)
  const historyButtonRef = useRef(null)
  const backRef = useRef(null)
  // "chat" or "history". The chat stays mounted (hidden) while the list
  // shows, so a reply on its way isn't lost.
  const [view, setView] = useState('chat')
  // Changing chatKey starts the chat afresh: a chosen or a new conversation
  const [chatKey, setChatKey] = useState(0)
  // Where focus goes after switching views
  const [focusNext, setFocusNext] = useState(null)
  // What the chat is doing (see ChatView): history waits while it connects
  const [chatStatus, setChatStatus] = useState('ready')

  useEffect(() => {
    if (!focusNext) return
    const target = { back: backRef, history: historyButtonRef, input: focusRef }[focusNext]
    target.current?.focus()
    setFocusNext(null)
  }, [focusNext, view, chatKey])

  // Signing out (or a session ending) always returns to the chat view
  useEffect(() => {
    if (!isSignedIn) setView('chat')
  }, [isSignedIn])

  // Signing in (in place of a guest, or after guest chat was refused) leaves
  // the sign in form
  useEffect(() => {
    if (!isGuest) setSignInMode(null)
  }, [isGuest, token])

  function showHistory() {
    setView('history')
    setFocusNext('back')
  }

  function backToChat() {
    setView('chat')
    setFocusNext('history')
  }

  // Continue a past conversation, or start a new one (created lazily on its
  // first message): the chat starts again with that conversation
  function switchConversation(id) {
    saveConversationId(id)
    setChatKey((key) => key + 1)
    setView('chat')
    setFocusNext('input')
  }

  // Move focus into the panel when it opens, and when what it shows changes:
  // the email field when signing in, the question input when chatting, and
  // otherwise (or when that can't take focus, such as a guest's message box
  // disabled at the limit) the panel itself
  useEffect(() => {
    const target = (isGuest && signInMode ? signInRef : focusRef).current
    target?.focus()
    if (!target || document.activeElement !== target) panelRef.current?.focus()
  }, [isSignedIn, isGuest, signInMode, guest.unavailable, guest.refusal])

  // A stored token may have expired since it was saved: check it once when
  // the panel opens. A 401 signs out with the session message (or, for a
  // guest, starts a new guest). For a guest it also counts the questions left.
  useEffect(() => {
    if (isGuest) refreshUsage()
    else if (isSignedIn) api.me()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    function onKeyDown(event) {
      if (event.key === 'Escape') {
        event.preventDefault()
        onClose()
      }
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [onClose])

  // On mobile the panel covers the page, so Tab cycles inside it
  function trapFocus(event) {
    if (!isMobile || event.key !== 'Tab') return
    const items = [...panelRef.current.querySelectorAll(FOCUSABLE)]
    if (items.length === 0) return
    const first = items[0]
    const last = items[items.length - 1]
    if (event.shiftKey && (document.activeElement === first || document.activeElement === panelRef.current)) {
      event.preventDefault()
      last.focus()
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault()
      first.focus()
    }
  }

  return (
    <section
      ref={panelRef}
      role="dialog"
      aria-modal={isMobile ? 'true' : undefined}
      aria-labelledby={titleId}
      tabIndex={-1}
      onKeyDown={trapFocus}
      className="panel-box fixed inset-0 z-50 flex flex-col bg-surface-100 text-ink outline-none motion-safe:animate-panel-in sm:inset-auto sm:bottom-8 sm:right-8 sm:h-panel-height sm:w-panel-width sm:rounded-lg sm:border sm:border-sand sm:shadow-panel"
    >
      {view === 'history' ? (
        <HistoryHeader titleId={titleId} onBack={backToChat} onClose={onClose} backRef={backRef} />
      ) : (
        <PanelHeader
          titleId={titleId}
          subtitle={SUBTITLE}
          onClose={onClose}
          // Accounts only (guests have no history), and not while the
          // assistant is waking: there is nothing to list yet
          onHistory={hasAccount && chatStatus !== 'connecting' ? showHistory : undefined}
          historyRef={historyButtonRef}
        />
      )}
      {/* Signed out: a guest starts straight away. If the API refused, its
          reason and a way to sign in; if it couldn't be reached, or an
          account's session has just ended, sign in (as before guests) */}
      {!isSignedIn && (
        notice ? <SignInForm emailRef={focusRef} />
        : guest.refusal ? (
          signInMode
            ? <SignInForm key={signInMode} emailRef={focusRef} initialMode={signInMode} onBack={() => setSignInMode(null)} backLabel="Back" />
            : <GuestRefused refusal={guest.refusal} onAccount={setSignInMode} headingRef={focusRef} />
        )
        : guest.unavailable ? <SignInForm emailRef={focusRef} />
        : <GuestStart />
      )}
      {isGuest && signInMode && (
        <SignInForm key={signInMode} emailRef={signInRef} initialMode={signInMode} onBack={() => setSignInMode(null)} />
      )}
      {isSignedIn && (
        // hidden, not unmounted, while the list or a guest's sign in shows
        <div className={view === 'chat' && !(isGuest && signInMode) ? 'flex min-h-0 flex-1 flex-col' : 'hidden'}>
          {/* A new token (signing in in place of a guest) starts the chat afresh */}
          <ChatView key={`${chatKey}:${token}`} inputRef={focusRef} onStatus={setChatStatus} onSignIn={setSignInMode} />
        </div>
      )}
      {hasAccount && view === 'history' && (
        <HistoryList
          currentId={loadConversationId()}
          onOpen={(id) => switchConversation(id)}
          onNew={() => switchConversation(null)}
        />
      )}
    </section>
  )
}
