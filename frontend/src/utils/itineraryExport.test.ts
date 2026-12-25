// @vitest-environment happy-dom

import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Artifact } from '../types/chat'
import {
  buildItineraryExportHtml,
  buildItineraryPlainText,
  copyItineraryForNotes,
  downloadItineraryHtml,
  exportFileName,
} from './itineraryExport'

function itinerary(): Artifact {
  return {
    id: 'trip-export',
    renderer: 'itinerary',
    title: '北京<皇城>&5日',
    provenance: { plugin: 'trip_planner' },
    data: {
      days: [
        {
          city: '北京',
          date: '2026-12-23',
          theme: '皇城',
          items: [
            {
              time: '09:00',
              name: '故宫',
              type: 'poi',
              notes: '建议提前预约',
              description: '红墙金瓦\n适合清晨游览',
              images: [
                {
                  url: '/api/knowledge/xhs-image?path=a.webp',
                  alt: '故宫<攻略>',
                  source: '小红书《故宫攻略》',
                  source_url: 'https://example.test/post',
                },
                { url: 'javascript:alert(1)', alt: '坏图' },
              ],
            },
            {
              time: '12:00',
              name: '午餐',
              type: 'meal',
              notes: '就近解决',
            },
          ],
        },
        {
          theme: '自由活动',
          items: [],
        },
      ],
    },
  }
}

function emptyItinerary(): Artifact {
  return {
    id: 'trip-empty',
    renderer: 'itinerary',
    title: '空行程',
    provenance: { plugin: 'trip_planner' },
    data: { days: [] },
  }
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('export helpers', () => {
  it('sanitizes the export file name and falls back to a default title', () => {
    expect(exportFileName(itinerary())).toBe('北京-皇城-&5日.html')
    expect(exportFileName({
      ...itinerary(),
      title: '   ',
    })).toBe('TripFlow 行程.html')
    expect(exportFileName({
      ...itinerary(),
      title: 'a/b:c*d?e"f<g>h|i\\j',
    })).toBe('a-b-c-d-e-f-g-h-i-j.html')
  })

  it('builds plain text with day headers, item types, copy, and safe sources', () => {
    const text = buildItineraryPlainText(itinerary())

    expect(text).toContain('北京<皇城>&5日')
    expect(text).toContain('第 1 天 · 2026-12-23 · 北京 · 皇城')
    expect(text).toContain('09:00 · 故宫 [景点]')
    expect(text).toContain('建议提前预约')
    expect(text).toContain('红墙金瓦\n适合清晨游览')
    expect(text).toContain('配图来源：小红书《故宫攻略》 https://example.test/post')
    expect(text).toContain('12:00 · 午餐 [餐饮]')
    expect(text).toContain('第 2 天 · 自由活动')
    expect(text).not.toContain('javascript:')
    expect(text).not.toContain('坏图')
    expect(buildItineraryPlainText(emptyItinerary())).toBe('空行程\n\n这份行程还没有每日安排。')
  })

  it('builds a standalone escaped HTML document with embedded images and source links', () => {
    const html = buildItineraryExportHtml(itinerary(), {
      baseUrl: 'https://tripflow.test',
      imageMap: {
        'https://tripflow.test/api/knowledge/xhs-image?path=a.webp':
          'data:image/webp;base64,AAAA',
      },
    })

    expect(html.startsWith('<!doctype html>')).toBe(true)
    expect(html).toContain('<html lang="zh-CN">')
    expect(html).toContain('<title>北京&lt;皇城&gt;&amp;5日</title>')
    expect(html).toContain('TripFlow 行程攻略')
    expect(html).toContain('2 天')
    expect(html).toContain('第 1 天')
    expect(html).toContain('2026-12-23')
    expect(html).toContain('北京')
    expect(html).toContain('皇城')
    expect(html).toContain('故宫')
    expect(html).toContain('景点')
    expect(html).toContain('建议提前预约')
    expect(html).toContain('红墙金瓦\n适合清晨游览')
    expect(html).toContain('src="data:image/webp;base64,AAAA"')
    expect(html).toContain('alt="故宫&lt;攻略&gt;"')
    expect(html).toContain('配图来源：')
    expect(html).toContain('href="https://example.test/post"')
    expect(html).toContain('target="_blank"')
    expect(html).toContain('rel="noopener noreferrer"')
    expect(html).toContain('这一天还没有具体安排。')
    expect(html).toContain('由 TripFlow 生成')
    expect(html).not.toContain('javascript:')
    expect(html).not.toContain('坏图')
    expect(html).not.toContain('<皇城>')
  })

  it('adds print pagination rules that keep itinerary items and images intact', () => {
    const html = buildItineraryExportHtml(itinerary())
    const styles = html.match(/<style>([\s\S]*?)<\/style>/)?.[1] ?? ''
    const print = styles.slice(styles.indexOf('@media print'))

    expect(print).toMatch(/\.export-day ol\s*\{\s*display:\s*block;/)
    expect(print).toMatch(
      /\.export-day li\s*\{[^}]*margin:\s*0 0 14px;[^}]*break-inside:\s*avoid-page;[^}]*page-break-inside:\s*avoid;/,
    )
    expect(print).toMatch(/\.export-day h2\s*\{[^}]*break-after:\s*avoid-page;[^}]*page-break-after:\s*avoid;/)
    expect(print).toMatch(/\.item-head\s*\{[^}]*break-after:\s*avoid-page;[^}]*page-break-after:\s*avoid;/)
    expect(print).toMatch(
      /figure,\s*img,\s*\.item-images,\s*\.item-image\s*\{[^}]*break-inside:\s*avoid-page;[^}]*page-break-inside:\s*avoid;/,
    )
    expect(print).toMatch(
      /\.item-copy,\s*\.item-notes\s*\{[^}]*break-inside:\s*avoid-page;[^}]*page-break-inside:\s*avoid;/,
    )
    expect(print).toMatch(
      /\.item-image figcaption\s*\{[^}]*break-before:\s*avoid-page;[^}]*page-break-before:\s*avoid;/,
    )
    expect(print).not.toMatch(/\.export-day\s*\{[^}]*break-inside/)
  })

  it('returns only the document body when fullDocument is false', () => {
    const html = buildItineraryExportHtml(itinerary(), { fullDocument: false })

    expect(html.startsWith('<main class="export-doc">')).toBe(true)
    expect(html).not.toContain('<!doctype html>')
    expect(html).not.toContain('<style>')
  })
})

describe('downloadItineraryHtml', () => {
  it('downloads a standalone HTML file with fetched images embedded as data URLs', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      blob: async () => new Blob(['fake-image'], { type: 'image/webp' }),
    })
    vi.stubGlobal('fetch', fetchMock)
    const createObjectURL = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:trip')
    const revokeObjectURL = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const anchorClick = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    const filename = await downloadItineraryHtml(itinerary())

    expect(filename).toBe('北京-皇城-&5日.html')
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls[0][0]).toBe(
      new URL('/api/knowledge/xhs-image?path=a.webp', window.location.origin).href,
    )
    expect(createObjectURL).toHaveBeenCalledOnce()
    const blob = createObjectURL.mock.calls[0][0] as Blob
    expect(blob.type).toBe('text/html;charset=utf-8')
    const html = await blob.text()
    expect(html).toContain('data:image/webp;base64,')
    expect(html).toContain('故宫')
    expect(anchorClick).toHaveBeenCalledOnce()
    expect(revokeObjectURL).not.toHaveBeenCalled()
  })
})

describe('copyItineraryForNotes', () => {
  it('writes rich text and plain text clipboard data when supported', async () => {
    class FakeClipboardItem {
      constructor(readonly items: Record<string, Blob>) {}
    }
    const write = vi.fn().mockResolvedValue(undefined)
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('ClipboardItem', FakeClipboardItem)
    vi.stubGlobal('navigator', { clipboard: { write, writeText } })
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')))

    const result = await copyItineraryForNotes(itinerary())

    expect(result).toBe('rich')
    expect(write).toHaveBeenCalledOnce()
    expect(writeText).not.toHaveBeenCalled()
    const item = write.mock.calls[0][0][0] as FakeClipboardItem
    expect(Object.keys(item.items).sort()).toEqual(['text/html', 'text/plain'])
    const html = await item.items['text/html'].text()
    const plain = await item.items['text/plain'].text()
    expect(html).toContain('故宫')
    expect(html).toContain('建议提前预约')
    expect(plain).toBe(buildItineraryPlainText(itinerary()))
  })

  it('falls back to plain text when rich clipboard writing fails', async () => {
    const write = vi.fn().mockRejectedValue(new Error('denied'))
    const writeText = vi.fn().mockResolvedValue(undefined)
    class FakeClipboardItem {
      constructor(readonly items: Record<string, Blob>) {}
    }
    vi.stubGlobal('ClipboardItem', FakeClipboardItem)
    vi.stubGlobal('navigator', { clipboard: { write, writeText } })
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')))

    const result = await copyItineraryForNotes(itinerary())

    expect(result).toBe('plain')
    expect(write).toHaveBeenCalledOnce()
    expect(writeText).toHaveBeenCalledWith(buildItineraryPlainText(itinerary()))
  })

  it('throws when the browser exposes no clipboard API', async () => {
    vi.stubGlobal('navigator', {})

    await expect(copyItineraryForNotes(itinerary())).rejects.toThrow('当前浏览器无法访问剪贴板')
  })
})
