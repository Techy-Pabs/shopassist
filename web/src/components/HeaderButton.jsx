// A control-sized icon button on the indigo header (history, back, close).
// text: a visible word beside the icon; label (the accessible name) must
// contain it, so what's announced matches what's seen.
export default function HeaderButton({ label, text, onClick, buttonRef, children }) {
  return (
    <button
      ref={buttonRef}
      type="button"
      onClick={onClick}
      aria-label={label}
      className={`flex h-control min-w-control shrink-0 cursor-pointer items-center justify-center gap-1.5 rounded-sm border-0 bg-transparent font-sans text-label text-surface-100 ${text ? 'px-2' : 'w-control'}`}
    >
      {children}
      {text && <span>{text}</span>}
    </button>
  )
}
