import DOMPurify from 'dompurify'
import { Marked, Renderer } from 'marked'

function escapeHtml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

function markdownInstance(): Marked {
  const renderer = new Renderer()
  // Raw HTML is not part of the app's markdown dialect. Showing it as text is
  // safer than passing it through and hoping the sanitizer knows every future
  // browser edge case.
  renderer.html = ({ text }: { text: string }) => escapeHtml(text)
  return new Marked({ renderer, gfm: true, breaks: true })
}

export function renderMarkdown(markdown: string): string {
  const rendered = markdownInstance().parse(markdown || '', { async: false }) as string
  const sanitized = DOMPurify.sanitize(rendered, {
    USE_PROFILES: { html: true },
    FORBID_TAGS: ['script', 'style', 'iframe', 'object', 'embed', 'form', 'input', 'button'],
    FORBID_ATTR: ['style', 'onerror', 'onclick', 'onload', 'srcdoc'],
  })
  const template = document.createElement('template')
  template.innerHTML = sanitized
  for (const link of template.content.querySelectorAll('a')) {
    const raw = link.getAttribute('href') || ''
    try {
      const url = new URL(raw, window.location.origin)
      if (!['http:', 'https:'].includes(url.protocol)) {
        link.removeAttribute('href')
      } else {
        link.setAttribute('href', raw)
        link.setAttribute('target', '_blank')
        link.setAttribute('rel', 'noopener noreferrer')
      }
    } catch {
      link.removeAttribute('href')
    }
  }
  return template.innerHTML
}
