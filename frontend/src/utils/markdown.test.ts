// @vitest-environment happy-dom
import { describe, expect, it } from 'vitest'
import { renderMarkdown } from './markdown'

describe('renderMarkdown', () => {
  it('strips raw HTML and script while retaining normal markdown', () => {
    const html = renderMarkdown('**安全** <b>raw</b><script>alert(1)</script>\n\n- 列表')
    expect(html).toContain('<strong>安全</strong>')
    expect(html).toContain('&lt;b&gt;raw&lt;/b&gt;')
    expect(html).not.toContain('<script')
    expect(html).not.toContain('<b>')
  })

  it('opens original links in a new tab without rewriting the URL', () => {
    const url = 'https://example.com/path?price=1200&from=tripflow'
    const template = document.createElement('template')
    template.innerHTML = renderMarkdown(`[查看机票](${url})`)
    const link = template.content.querySelector('a')
    expect(link?.getAttribute('href')).toBe(url)
    expect(link?.getAttribute('target')).toBe('_blank')
    expect(link?.getAttribute('rel')).toBe('noopener noreferrer')
  })

  it('removes executable link protocols', () => {
    const html = renderMarkdown('[危险](javascript:alert(1))')
    expect(html).not.toContain('javascript:')
    expect(html).not.toContain('href=')
  })
})
