// The store's WhatsApp number from VITE_WHATSAPP_NUMBER, as shown
// ("+234 801 234 5678") and as a wa.me link (digits only). null when it
// isn't set: no number is ever made up, and email is the way to reach a person.
export function whatsappFrom(value) {
  const number = (value ?? '').trim()
  const digits = number.replace(/\D/g, '')
  if (!digits) return null
  return { number, url: `https://wa.me/${digits}` }
}

// Everything specific to the store lives here, so the widget can serve a
// different store by changing this file (and the API's knowledge base).
export const store = {
  name: 'Loom & Lane',
  monogram: 'L&L',
  supportEmail: 'support@loomandlane.example',
  // { number, url } or null: set VITE_WHATSAPP_NUMBER to show it
  whatsapp: whatsappFrom(import.meta.env.VITE_WHATSAPP_NUMBER),
  supportHours: 'Monday to Saturday, 9am to 6pm',
}

export const launcher = {
  label: 'Ask Loom & Lane',
  // Slides in beside the button a moment after the page loads
  note: 'Ask our AI assistant',
}
