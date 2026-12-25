import type { Artifact } from '../types/chat'
import { itemTypeLabel } from './mapRoute'

interface ExportImage {
  url: string
  alt?: string
  source?: string
  source_url?: string
}

interface ExportItem {
  name?: string
  title?: string
  type?: string
  time?: string
  notes?: string
  description?: string
  images?: ExportImage[]
}

interface ExportDay {
  city?: string
  date?: string
  theme?: string
  items?: ExportItem[]
}

export interface ExportHtmlOptions {
  baseUrl?: string
  imageMap?: Map<string, string> | Record<string, string>
  fullDocument?: boolean
}

export type NotesCopyResult = 'rich' | 'plain'

function object(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
}

function text(value: unknown): string {
  if (value == null || value === '') return ''
  return String(value)
}

function escapeHtml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

function currentOrigin(): string {
  if (typeof window !== 'undefined' && window.location?.origin) return window.location.origin
  return 'http://localhost'
}

function safeUrl(value: unknown, baseUrl = currentOrigin()): string {
  const raw = text(value).trim()
  if (!raw) return ''
  try {
    const parsed = new URL(raw, baseUrl)
    return ['http:', 'https:'].includes(parsed.protocol) ? parsed.href : ''
  } catch {
    return ''
  }
}

function imageUrl(value: unknown, baseUrl = currentOrigin()): string {
  const raw = text(value).trim()
  if (!raw) return ''
  if (/^data:image\//i.test(raw)) return raw
  return safeUrl(raw, baseUrl)
}

function parseImages(value: unknown, baseUrl = currentOrigin()): ExportImage[] {
  if (!Array.isArray(value)) return []
  const images: ExportImage[] = []
  for (const entry of value) {
    const image = object(entry)
    if (!image) continue
    const rawUrl = text(image.url).trim()
    if (!rawUrl) continue
    const url = imageUrl(rawUrl, baseUrl)
    if (!url) continue
    images.push({
      url,
      alt: text(image.alt).trim() || undefined,
      source: text(image.source).trim() || undefined,
      source_url: safeUrl(image.source_url, baseUrl) || undefined,
    })
  }
  return images
}

function parseDays(artifact: Artifact, baseUrl = currentOrigin()): ExportDay[] {
  const data = object(artifact.data)
  const rawDays = Array.isArray(data?.days) ? data.days : []
  const days: ExportDay[] = []
  for (const rawDay of rawDays) {
    const day = object(rawDay)
    if (!day) continue
    const rawItems = Array.isArray(day.items) ? day.items : []
    const items: ExportItem[] = []
    for (const rawItem of rawItems) {
      const item = object(rawItem)
      if (!item) continue
      items.push({
        name: text(item.name).trim() || undefined,
        title: text(item.title).trim() || undefined,
        type: text(item.type).trim() || undefined,
        time: text(item.time).trim() || undefined,
        notes: text(item.notes).trim() || undefined,
        description: text(item.description).trim() || undefined,
        images: parseImages(item.images, baseUrl),
      })
    }
    days.push({
      city: text(day.city).trim() || undefined,
      date: text(day.date).trim() || undefined,
      theme: text(day.theme).trim() || undefined,
      items,
    })
  }
  return days
}

function itemTitle(item: ExportItem): string {
  return item.name || item.title || '行程项目'
}

function artifactTitle(artifact: Artifact): string {
  return text(artifact.title).trim() || 'TripFlow 行程'
}

function sourceLabel(image: ExportImage): string {
  return image.source || image.source_url || ''
}

export function exportFileName(artifact: Artifact): string {
  const safe = artifactTitle(artifact)
    .replace(/[\\/:*?"<>|]+/g, '-')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 60)
  return `${safe || 'TripFlow行程'}.html`
}

export function buildItineraryPlainText(artifact: Artifact): string {
  const days = parseDays(artifact)
  const lines: string[] = [artifactTitle(artifact), '']
  days.forEach((day, dayIndex) => {
    const header = [
      `第 ${dayIndex + 1} 天`,
      day.date || '',
      day.city || '',
      day.theme || '',
    ].filter(Boolean).join(' · ')
    lines.push(header)
    for (const item of day.items || []) {
      const type = itemTypeLabel(item.type)
      lines.push(`${item.time || '—'} · ${itemTitle(item)}${type ? ` [${type}]` : ''}`)
      if (item.notes) lines.push(item.notes)
      if (item.description) lines.push(item.description)
      for (const image of item.images || []) {
        const label = sourceLabel(image)
        if (label) lines.push(`配图来源：${label}${image.source_url && image.source ? ` ${image.source_url}` : ''}`)
      }
    }
    lines.push('')
  })
  if (!days.length) lines.push('这份行程还没有每日安排。')
  return lines.join('\n').trimEnd()
}

function imageLookup(
  imageMap: ExportHtmlOptions['imageMap'],
  rawUrl: string,
): string {
  if (!imageMap) return ''
  if (imageMap instanceof Map) return imageMap.get(rawUrl) || ''
  return imageMap[rawUrl] || ''
}

function exportImagesHtml(
  images: ExportImage[],
  options: ExportHtmlOptions,
): string {
  const baseUrl = options.baseUrl || currentOrigin()
  const cards: string[] = []
  for (const image of images) {
    const src = imageLookup(options.imageMap, image.url)
      || imageUrl(image.url, baseUrl)
    if (!src) continue
    const source = sourceLabel(image)
    const sourceUrl = image.source_url || ''
    const caption = source
      ? `配图来源：${sourceUrl
        ? `<a href="${escapeHtml(sourceUrl)}" target="_blank" rel="noopener noreferrer">${escapeHtml(source)}</a>`
        : escapeHtml(source)}`
      : ''
    cards.push(
      `<figure class="item-image">`
      + `<img src="${escapeHtml(src)}" alt="${escapeHtml(image.alt || '配图')}" />`
      + (caption ? `<figcaption>${caption}</figcaption>` : '')
      + `</figure>`,
    )
  }
  return cards.length
    ? `<div class="item-images">${cards.join('')}</div>`
    : ''
}

const EXPORT_STYLES = `
  @page { size: A4; margin: 14mm; }
  * { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; background: #fff; color: #1f2328; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
    font-size: 13px;
    line-height: 1.72;
    -webkit-print-color-adjust: exact;
    print-color-adjust: exact;
  }
  .export-doc { max-width: 760px; margin: 0 auto; padding: 32px 24px 40px; }
  .export-kicker { margin: 0 0 6px; color: #2563eb; font-size: 11px; font-weight: 700; letter-spacing: .08em; }
  .export-header { margin-bottom: 22px; padding-bottom: 16px; border-bottom: 1px solid #e5e7eb; }
  .export-header h1 { margin: 0; font-size: 26px; font-weight: 700; line-height: 1.35; }
  .export-meta { margin: 8px 0 0; color: #6b7280; font-size: 12px; }
  .export-day { padding: 18px 0 20px; border-top: 1px solid #e5e7eb; }
  .export-day:first-of-type { border-top: 0; }
  .export-day h2 { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; margin: 0 0 12px; font-size: 17px; line-height: 1.4; }
  .day-badge { display: inline-block; padding: 2px 8px; border-radius: 999px; background: #eff6ff; color: #2563eb; font-size: 11px; font-weight: 700; }
  .day-city { color: #2563eb; font-size: 13px; font-weight: 600; }
  .day-date { color: #6b7280; font-size: 12px; font-weight: 400; }
  .day-theme { color: #374151; font-size: 14px; font-weight: 600; }
  .export-day ol { display: grid; gap: 14px; margin: 0; padding: 0 0 0 18px; list-style: none; }
  .export-day li { position: relative; padding-left: 14px; }
  .export-day li::before { position: absolute; top: 8px; left: 0; width: 5px; height: 5px; border-radius: 50%; background: #2563eb; content: ""; }
  .item-head { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; }
  .item-time { color: #6b7280; font-size: 12px; font-variant-numeric: tabular-nums; }
  .item-head strong { font-size: 14px; font-weight: 650; }
  .item-type { padding: 1px 7px; border-radius: 6px; background: #f3f4f6; color: #4b5563; font-size: 10px; }
  .item-copy { margin: 4px 0 0; color: #4b5563; white-space: pre-wrap; overflow-wrap: anywhere; }
  .item-notes { color: #6b7280; font-size: 12px; }
  .item-images { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; margin-top: 9px; max-width: 520px; }
  .item-image { margin: 0; }
  .item-image img { display: block; width: 100%; max-height: 200px; border-radius: 10px; object-fit: cover; }
  .item-image figcaption { margin-top: 4px; color: #6b7280; font-size: 10.5px; line-height: 1.5; overflow-wrap: anywhere; }
  .item-image a { color: #2563eb; text-decoration: none; }
  .export-empty { color: #6b7280; }
  .export-footer { margin-top: 26px; padding-top: 12px; border-top: 1px solid #e5e7eb; color: #9ca3af; font-size: 10px; }
  @media print {
    .export-doc { max-width: none; padding: 0; }
    .export-day ol { display: block; }
    .export-day li { margin: 0 0 14px; break-inside: avoid-page; page-break-inside: avoid; }
    .export-day li:last-child { margin-bottom: 0; }
    .export-day h2 { break-after: avoid-page; page-break-after: avoid; }
    .item-head { break-after: avoid-page; page-break-after: avoid; }
    .item-copy, .item-notes { break-inside: avoid-page; page-break-inside: avoid; }
    figure, img, .item-images, .item-image { break-inside: avoid-page; page-break-inside: avoid; }
    .item-image figcaption { break-before: avoid-page; page-break-before: avoid; }
  }
`

export function buildItineraryExportHtml(
  artifact: Artifact,
  options: ExportHtmlOptions = {},
): string {
  const baseUrl = options.baseUrl || currentOrigin()
  const days = parseDays(artifact, baseUrl)
  const title = artifactTitle(artifact)
  const cities = Array.from(new Set(days.map((day) => day.city).filter(Boolean)))
  const meta = `${days.length} 天${cities.length >= 2 ? ` · ${cities.length} 城` : ''}`
  const dayHtml = days.map((day, dayIndex) => {
    const items = (day.items || []).map((item) => {
      const type = itemTypeLabel(item.type)
      const paragraphs = [
        item.notes ? `<p class="item-copy item-notes">${escapeHtml(item.notes)}</p>` : '',
        item.description ? `<p class="item-copy">${escapeHtml(item.description)}</p>` : '',
      ].join('')
      return `<li>`
        + `<div class="item-head">`
        + `<span class="item-time">${escapeHtml(item.time || '—')}</span>`
        + `<strong>${escapeHtml(itemTitle(item))}</strong>`
        + (type ? `<span class="item-type">${escapeHtml(type)}</span>` : '')
        + `</div>`
        + paragraphs
        + exportImagesHtml(item.images || [], { ...options, baseUrl })
        + `</li>`
    }).join('')
    return `<section class="export-day">`
      + `<h2>`
      + `<span class="day-badge">第 ${dayIndex + 1} 天</span>`
      + (day.city ? `<span class="day-city">${escapeHtml(day.city)}</span>` : '')
      + (day.date ? `<span class="day-date">${escapeHtml(day.date)}</span>` : '')
      + (day.theme ? `<span class="day-theme">${escapeHtml(day.theme)}</span>` : '')
      + `</h2>`
      + (items ? `<ol>${items}</ol>` : '<p class="export-empty">这一天还没有具体安排。</p>')
      + `</section>`
  }).join('')
  const body = `<main class="export-doc">`
    + `<header class="export-header">`
    + `<p class="export-kicker">TripFlow 行程攻略</p>`
    + `<h1>${escapeHtml(title)}</h1>`
    + `<p class="export-meta">${escapeHtml(meta)}</p>`
    + `</header>`
    + (dayHtml || '<p class="export-empty">这份行程还没有每日安排。</p>')
    + `<footer class="export-footer">由 TripFlow 生成</footer>`
    + `</main>`
  if (options.fullDocument === false) return body
  return `<!doctype html>`
    + `<html lang="zh-CN">`
    + `<head>`
    + `<meta charset="utf-8" />`
    + `<meta name="viewport" content="width=device-width, initial-scale=1" />`
    + `<title>${escapeHtml(title)}</title>`
    + `<style>${EXPORT_STYLES}</style>`
    + `</head>`
    + `<body>${body}</body>`
    + `</html>`
}

function collectImageUrls(artifact: Artifact): string[] {
  const urls: string[] = []
  for (const day of parseDays(artifact)) {
    for (const item of day.items || []) {
      for (const image of item.images || []) {
        if (image.url && !urls.includes(image.url)) urls.push(image.url)
      }
    }
  }
  return urls
}

function blobToDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result || ''))
    reader.onerror = () => reject(reader.error || new Error('读取图片失败'))
    reader.readAsDataURL(blob)
  })
}

async function fetchImageMap(artifact: Artifact): Promise<Map<string, string>> {
  const map = new Map<string, string>()
  if (typeof fetch !== 'function') return map
  const urls = collectImageUrls(artifact)
  await Promise.all(urls.map(async (rawUrl) => {
    try {
      const response = await fetch(rawUrl, { credentials: 'same-origin' })
      if (!response.ok) return
      const blob = await response.blob()
      if (!blob.size) return
      map.set(rawUrl, await blobToDataUrl(blob))
    } catch {
      // Remote or unavailable images keep their original URL in the export.
    }
  }))
  return map
}

export async function downloadItineraryHtml(artifact: Artifact): Promise<string> {
  const imageMap = await fetchImageMap(artifact)
  const html = buildItineraryExportHtml(artifact, { imageMap, fullDocument: true })
  const blob = new Blob([html], { type: 'text/html;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  const filename = exportFileName(artifact)
  link.href = url
  link.download = filename
  link.style.display = 'none'
  document.body.appendChild(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  return filename
}

export async function copyItineraryForNotes(artifact: Artifact): Promise<NotesCopyResult> {
  const plain = buildItineraryPlainText(artifact)
  const clipboard = typeof navigator !== 'undefined' ? navigator.clipboard : undefined
  if (!clipboard) throw new Error('当前浏览器无法访问剪贴板')
  if (clipboard.write && typeof ClipboardItem !== 'undefined') {
    try {
      const imageMap = await fetchImageMap(artifact)
      const html = buildItineraryExportHtml(artifact, { imageMap, fullDocument: true })
      const item = new ClipboardItem({
        'text/html': new Blob([html], { type: 'text/html' }),
        'text/plain': new Blob([plain], { type: 'text/plain' }),
      })
      await clipboard.write([item])
      return 'rich'
    } catch {
      // Fall through to plain-text clipboard support.
    }
  }
  if (clipboard.writeText) {
    await clipboard.writeText(plain)
    return 'plain'
  }
  throw new Error('当前浏览器无法写入剪贴板')
}

async function waitForImages(doc: Document): Promise<void> {
  const images = Array.from(doc.images || [])
  await Promise.all(images.map((image) => {
    if (image.complete) return Promise.resolve()
    return new Promise<void>((resolve) => {
      const done = () => resolve()
      image.addEventListener('load', done, { once: true })
      image.addEventListener('error', done, { once: true })
      window.setTimeout(done, 2000)
    })
  }))
  const fonts = (doc as Document & { fonts?: { ready?: Promise<unknown> } }).fonts
  if (fonts?.ready) {
    try {
      await fonts.ready
    } catch {
      // Font readiness is best-effort.
    }
  }
}

export async function printItinerary(artifact: Artifact): Promise<void> {
  if (typeof document === 'undefined' || typeof window === 'undefined') {
    throw new Error('当前环境不支持打印')
  }
  const html = buildItineraryExportHtml(artifact, {
    baseUrl: window.location.origin,
    fullDocument: true,
  })
  const frame = document.createElement('iframe')
  frame.setAttribute('aria-hidden', 'true')
  frame.tabIndex = -1
  frame.style.position = 'fixed'
  frame.style.right = '0'
  frame.style.bottom = '0'
  frame.style.width = '0'
  frame.style.height = '0'
  frame.style.border = '0'
  frame.style.visibility = 'hidden'
  document.body.appendChild(frame)
  const doc = frame.contentDocument
  const win = frame.contentWindow
  if (!doc || !win) {
    frame.remove()
    throw new Error('无法打开打印视图')
  }
  const cleanup = () => frame.remove()
  try {
    doc.open()
    doc.write(html)
    doc.close()
    await waitForImages(doc)
    win.addEventListener('afterprint', () => window.setTimeout(cleanup, 100), { once: true })
    window.setTimeout(cleanup, 60_000)
    win.focus()
    win.print()
  } catch (error) {
    cleanup()
    throw error
  }
}
