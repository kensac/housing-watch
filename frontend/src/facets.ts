// Which filters each list page shows as buttons (components/Facets.tsx draws them).
import type { Page } from './api'

// The filters a page shows as buttons, each owning one operator of one field: `pick` a set of values (in), set a
// `max` (le), or keep what happened `recent`ly (last). Anything else is a condition for "More filters".
export type Spec =
  | { kind: 'pick'; field: string; label?: string }
  | { kind: 'max'; field: string; label: string; steps: readonly number[]; unit: 'money' | 'minutes' }
  | { kind: 'recent'; field: string; label: string }

// The quick choices a max offers; any other amount can be typed. Rents step through the range NYC's affordable
// listings advertise; commutes through the half-hour marks people plan a day around.
const RENT_STEPS = [1500, 2000, 2500, 3000, 3500] as const
const COMMUTE_STEPS = [20, 30, 45, 60] as const
export const RECENT = [
  { amount: 1, unit: 'days', label: 'Last 24 hours' },
  { amount: 7, unit: 'days', label: 'Last 7 days' },
  { amount: 30, unit: 'days', label: 'Last 30 days' },
] as const

const LISTING_FACETS: Spec[] = [
  { kind: 'pick', field: 'verdict' },
  { kind: 'pick', field: 'status' },
  { kind: 'pick', field: 'borough' },
  { kind: 'pick', field: 'units_size', label: 'Size' },
  { kind: 'max', field: 'units_rent', label: 'Rent', steps: RENT_STEPS, unit: 'money' },
  { kind: 'max', field: 'commute', label: 'Commute', steps: COMMUTE_STEPS, unit: 'minutes' },
  { kind: 'pick', field: 'application_group', label: 'Application' },
]

export const FACETS: Record<Page, Spec[]> = {
  listings: LISTING_FACETS,
  units: LISTING_FACETS,
  events: [
    { kind: 'recent', field: 'at', label: 'When' },
    { kind: 'pick', field: 'type', label: 'Event' },
    { kind: 'pick', field: 'listing_verdict', label: 'Verdict' },
    { kind: 'pick', field: 'listing_borough', label: 'Borough' },
    { kind: 'pick', field: 'source' },
  ],
}

export const OP = { pick: 'in', max: 'le', recent: 'last' } as const

/** The (field, operator) pairs the page's buttons own, so the rest of the filter can be shown as chips. */
export const facetOwns = (page: Page, field: string, op: string) => FACETS[page].some((s) => s.field === field && OP[s.kind] === op)
