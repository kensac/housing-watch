import type { EventType, Listing, Status } from './api'

// Every number, date and time goes through Intl in the browser's locale; money is always USD.

const NBSP = '\u00a0'
const usd = new Intl.NumberFormat(undefined, { style: 'currency', currency: 'USD', maximumFractionDigits: 0 })
const integer = new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 })
const percent = new Intl.NumberFormat(undefined, { style: 'percent', maximumFractionDigits: 1 })
const seconds = new Intl.NumberFormat(undefined, { style: 'unit', unit: 'second', unitDisplay: 'narrow', maximumFractionDigits: 1 })
const dateTime = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' })
const calendarDate = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeZone: 'UTC' })
const relative = new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' })

export const money = (v: number | null | undefined) => (v == null ? '—' : usd.format(Math.round(v)))
export const num = (v: number | null | undefined) => (v == null ? '—' : integer.format(v))
export const pct = (v: number | null | undefined) => (v == null ? '—' : percent.format(v / 100))
export const minutes = (v: number | null | undefined) => (v == null ? '—' : `${integer.format(v)}${NBSP}min`)

/** "34 min · A → F · 6 min walk" */
export function commute(min: number | null | undefined, route: Listing['commute_route'] | undefined): string {
  if (min == null) return '—'
  const parts = [minutes(min)]
  if (route?.lines.length) parts.push(route.lines.join(' → '))
  if (route?.walk_min) parts.push(`${minutes(route.walk_min)} walk`)
  return parts.join(' · ')
}

const words = (s: string) => ` ${s.toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim()} `

/** The detail line under a listing's title: its address, unless the title already starts with it (many sources
 * name a listing by its street address), and its borough, unless the address already gives it as the locality
 * ("…Ave, Brooklyn", "…Ave Brooklyn, NY 11229"; not a street named for it, like Queens Plaza North). */
export function place(title: string, address: string | null | undefined, borough: string | null | undefined /* a BOROUGH name */): string[] {
  const out = address && !words(title).startsWith(words(address)) ? [address] : []
  const named = borough && address && new RegExp(`\\b${borough}\\s*(,|$|\\bNY\\b|\\d{5})`, 'i').test(address)
  if (borough && !named) out.push(borough)
  return out
}

export function range(lo: number | null, hi: number | null, fmt: (v: number) => string): string {
  if (lo == null && hi == null) return '—'
  if (lo == null || hi == null || lo === hi) return fmt((lo ?? hi)!)
  return `${fmt(lo)}–${fmt(hi)}`
}

const UNITS: [Intl.RelativeTimeFormatUnit, number][] = [
  ['year', 31_536_000], ['month', 2_592_000], ['week', 604_800], ['day', 86_400], ['hour', 3600], ['minute', 60],
]

/** Relative time ("3 hours ago", "in 2 days"); "now" under a minute. */
export function ago(t: string | null | undefined): string {
  if (!t) return 'never'
  const s = (new Date(t).getTime() - Date.now()) / 1000
  if (Number.isNaN(s)) return t
  for (const [unit, size] of UNITS) if (Math.abs(s) >= size) return relative.format(Math.round(s / size), unit)
  return relative.format(0, 'second')
}

export const when = (t: string | null | undefined) => (t ? dateTime.format(new Date(t)) : '—')

const dayMonth = new Intl.DateTimeFormat(undefined, { day: 'numeric', month: 'short' })

/** How long a tracker row has been in its stage: "for 12 days", or "since 20 Oct" when the stage predates
 * tracking (only the first sync's date is known). */
export function stageAge(since: string | null | undefined, baseline?: boolean): string | null {
  if (!since) return null
  if (baseline) return `since ${dayMonth.format(new Date(since))}`
  const days = Math.floor((Date.now() - new Date(since).getTime()) / 86_400_000)
  if (Number.isNaN(days)) return null
  return days < 1 ? 'since today' : `for ${integer.format(days)} day${days === 1 ? '' : 's'}`
}

/** A calendar date as sources give it (YYYY-MM-DD), formatted without shifting it across time zones. */
export function date(d: string | null | undefined): string {
  if (!d) return '—'
  return /^\d{4}-\d{2}-\d{2}$/.test(d) ? calendarDate.format(new Date(`${d}T00:00:00Z`)) : d
}

export function duration(s: number | null | undefined): string {
  if (s == null) return '—'
  if (s < 60) return seconds.format(s)
  return `${integer.format(Math.floor(s / 60))}m${NBSP}${String(Math.floor(s % 60)).padStart(2, '0')}s`
}

export const VERDICT_COLOR = { eligible: 'green', possible: 'yellow', excluded: 'gray' } as const
export const STATUS_COLOR: Record<Status, string> = {
  open: 'green', waitlist: 'blue', upcoming: 'cyan', unknown: 'yellow', closed: 'gray', gone: 'red',
}
export const EVENT_COLOR: Record<EventType, string> = {
  new: 'green', reopened: 'teal', changed: 'blue', closed: 'gray', gone: 'red', page_changed: 'violet',
  watching: 'gray', source_failed: 'red', source_recovered: 'green',
}
