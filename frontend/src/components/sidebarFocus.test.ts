import { describe, expect, it } from 'vitest'
import sidebarSource from './shell/Sidebar.vue?raw'

describe('sidebar search focus styling', () => {
  it('leaves focus feedback to the search row instead of the inner input ring', () => {
    const focusRule = sidebarSource.match(
      /\.conversation-search input:focus,\s*\.conversation-search input:focus-visible\s*\{([^}]*)\}/,
    )?.[1] || ''

    expect(focusRule).toContain('outline: 0')
    expect(focusRule).toContain('box-shadow: none')
    expect(sidebarSource).toContain('.conversation-search:focus-within')
  })
})
