import { Alert, Anchor, Button, Center, Group, Loader, Stack, Table, Text, UnstyledButton } from '@mantine/core'
import { useIntersection } from '@mantine/hooks'
import { IconAlertTriangle, IconArrowDown, IconArrowUp, IconArrowsSort, IconListSearch } from '@tabler/icons-react'
import { lazy, memo, Suspense, useEffect, type ReactNode } from 'react'
import { useNavigate } from 'react-router-dom'

import type { Chip, Page } from '../api'
import { stateUrl, viewState, type ListState } from '../filters'
import { num } from '../format'
import { openHref, rowClick, TITLES, useListState, useMeta, useTitle, useViews, type SetState } from '../hooks'
import { Facets } from './Facets'
import { FilterBar } from './FilterBar'
import { MapBoundary } from './MapBoundary'
import classes from './ListPage.module.css'
import { Loading, LoadError } from './State'
import { SearchInput, Toolbar } from './Toolbar'
import { FILL } from '../layout'
import { ViewBar } from './ViewBar'

// the map and its GL library load the first time someone opens it
const ListingMap = lazy(() => import('./ListingMap'))

export type ListCtx = ReturnType<typeof useListState>
/** What a page's table renders from: the state, known to have loaded. */
export type ReadyCtx = Omit<ListCtx, 'state'> & { state: ListState }

/** A list page: its saved view, toolbar and filters, then whatever table `children` renders for the state. */
export function ListPage({ page, chips, summary, children, search = true, error, retry }: {
  page: Page; chips: Chip[]; summary: ReactNode; search?: boolean
  error?: unknown; retry?: () => void
  children: (ctx: ReadyCtx) => ReactNode
}) {
  const ctx = useListState(page)
  const meta = useMeta()
  const views = useViews()
  const navigate = useNavigate()
  useTitle(ctx.view?.name ?? TITLES[page])
  // a bare page URL opens the page's default view, if the user made one
  const dflt = views.data?.find((v) => v.page === page && v.is_default)
  useEffect(() => {
    if (ctx.bare && dflt) navigate(stateUrl(viewState(dflt), meta.data, dflt.id), { replace: true })
  }, [ctx.bare, dflt, meta.data, navigate, page])
  const setupError = meta.error ?? views.error
  if (setupError) return <LoadError what="the page setup" error={setupError} retry={() => { meta.refetch(); views.refetch() }} />
  const state = ctx.state
  if (!ctx.ready || !state) return <Loading rows={10} label={`Loading ${TITLES[page].toLowerCase()}…`} />
  const gone = state.page !== 'events' && state.gone
  return (
    <Stack gap={0} h={FILL}>
      <ViewBar state={state} view={ctx.view} modified={ctx.modified} tools={<Toolbar state={state} set={ctx.set} map={state.page === 'events' ? undefined : ctx.map} />} />
      <Group gap={6} mt="md" align="center">
        {search && state.page !== 'events' && <SearchInput page={page} q={state.q} set={ctx.set} />}
        <Facets page={page} filter={state.filter} q={state.page === 'events' ? '' : state.q} gone={gone}
          onChange={(filter) => ctx.set({ filter })} />
        <FilterBar page={page} filter={state.filter} chips={chips} q={state.page === 'events' ? '' : state.q} gone={gone}
          onChange={(filter) => ctx.set({ filter })} />
      </Group>
      {ctx.unreadable && (
        <Alert mt="sm" color="orange" variant="light" icon={<IconAlertTriangle size={16} aria-hidden />}
          title="This link’s filter could not be read">It names a field, operator or value this page does not have, so the list is unfiltered.</Alert>
      )}
      {/* the line keeps its height while the first page loads, so the table does not jump down when it arrives */}
      <Text size="xs" c="dimmed" aria-live="polite" mt="sm" mb="xs" mih="1lh">{summary}</Text>
      {error ? <LoadError what={TITLES[page].toLowerCase()} error={error} retry={retry} />
        : ctx.map && state.page !== 'events' ? (
          <div className={classes.split}>
            <div className={classes.listPane}>{children({ ...ctx, state })}</div>
            <div className={classes.mapPane}>
              <MapBoundary>
                <Suspense fallback={<Center h="100%"><Loader size="sm" /></Center>}>
                  <ListingMap filter={state.filter} q={state.q} gone={state.gone} open={ctx.open} onOpen={(k) => ctx.set({ open: k })} />
                </Suspense>
              </MapBoundary>
            </div>
          </div>
        ) : children({ ...ctx, state })}
    </Stack>
  )
}

/** "1,234 listings · 12 eligible · 30 possible · 1,192 excluded": verdict counts ignore a verdict filter. Removed
 * listings are hidden unless shown (`gone`, the toggle here, which the list and its map share) or a filter asks
 * about removal; then there is nothing to toggle. */
export function Summary({ total, noun, vc, hiddenGone, gone, setGone }: {
  total: number; noun: string; vc?: Record<string, number>; hiddenGone: boolean; gone: boolean; setGone: (gone: boolean) => void
}) {
  const toggle = (label: string) => (
    <Anchor component="button" type="button" fz="inherit" c="dimmed" underline="always" className={classes.toggle}
      onClick={() => setGone(!gone)} aria-pressed={gone}>{label}</Anchor>
  )
  return (
    <>
      <b className={classes.total}>{num(total)}</b> {noun}
      {vc && <span title="Counts by verdict ignore a verdict filter">: {num(vc.eligible)} eligible, {num(vc.possible)} possible, {num(vc.excluded)} excluded</span>}
      {hiddenGone && <span className={classes.quiet}> · removed listings hidden · {toggle('Show removed')}</span>}
      {gone && <span className={classes.quiet}> · removed listings shown · {toggle('Hide removed')}</span>}
    </>
  )
}

export type Cells<T, C extends string = string, S extends string = string> = Record<C, { label: string; sort?: S; right?: boolean; cell: (x: T) => ReactNode }>

interface RowsProps<T> {
  page: 'listings' | 'units' | 'events'
  rows: T[]
  cols: string // the shown column keys, comma-joined so the memo compares a string
  base: string // the list's query without `open` (useListState().base)
  cells: Cells<T>
  rowKey: (x: T) => string | number
  openKey: (x: T) => string | null // the listing a row opens, if any
  lead: (x: T, to: string | null) => ReactNode // the leading cell(s), given the row's link
  dim?: (x: T) => boolean
}

/** A list's rows. Memoized on the list itself, so opening or closing the drawer (a URL change) does not
 * re-render thousands of loaded rows. */
export const ListRows = memo(function ListRows<T>({ page, rows, cols, base, cells, rowKey, openKey, lead, dim }: RowsProps<T>) {
  const navigate = useNavigate()
  const shown = cols.split(',').filter((c) => c in cells)
  return rows.map((x) => {
    const k = openKey(x)
    const to = k ? openHref(page, base, k) : null
    return (
      <Table.Tr key={rowKey(x)} onClick={to ? rowClick(() => navigate(to)) : undefined} style={{ cursor: to ? 'pointer' : undefined }}
        className={dim?.(x) ? classes.dim : undefined}>
        {lead(x, to)}
        {shown.map((c) => <Table.Td key={c} ta={cells[c].right ? 'right' : undefined} style={{ whiteSpace: 'nowrap' }}>{cells[c].cell(x)}</Table.Td>)}
      </Table.Tr>
    )
  })
}) as <T>(p: RowsProps<T>) => ReactNode

/** The leading cell of a list row: a title line over a muted detail line; it gets whatever width the other columns leave. */
export const LeadTd = ({ children }: { children: ReactNode }) => <Table.Td className={classes.lead}>{children}</Table.Td>

/** The dense, sticky-header table every list page uses; dimmed while a changed query is loading. */
export function ListTable({ label, minWidth, stale, children }: { label: string; minWidth: number; stale: boolean; children: ReactNode }) {
  return (
    <Table.ScrollContainer type="native" minWidth={minWidth} flex={1} mih={0} style={{ scrollPaddingTop: 40 }}>
      <Table stickyHeader highlightOnHover tabularNums fz="sm" className={classes.table} aria-label={label} aria-busy={stale}>
        {children}
      </Table>
    </Table.ScrollContainer>
  )
}

/** A column header that sorts by `sort` (in its natural direction; click again to reverse); `lead` marks the column
 * that takes the slack. */
export function SortTh({ label, sort, state, set, ta, lead }: {
  label: string; sort?: string; state?: ListState; set?: SetState; ta?: 'right'; lead?: boolean
}) {
  const meta = useMeta().data
  const className = lead ? classes.lead : undefined
  if (!sort || !state || !set || state.page === 'events') return <Table.Th ta={ta} className={className}>{label}</Table.Th>
  const first = state.sort[0]
  const on = first?.field === sort
  const desc = on && first?.direction === 'desc'
  const natural = meta?.pages[state.page].sorts.find((s) => s.field === sort)?.natural ?? 'asc'
  const Icon = !on ? IconArrowsSort : desc ? IconArrowDown : IconArrowUp
  return (
    <Table.Th ta={ta} className={className} aria-sort={on ? (desc ? 'descending' : 'ascending') : 'none'}>
      <UnstyledButton className={classes.sort} data-on={on || undefined} data-right={ta === 'right' || undefined}
        onClick={() => set({ sort: [{ field: sort, direction: on ? (desc ? 'asc' : 'desc') : natural }] })}>
        {label}<Icon size={14} className={classes.sortIcon} aria-hidden />
      </UnstyledButton>
    </Table.Th>
  )
}

/** The last row of an infinitely scrolling table: loads the next batch when it scrolls into view. */
export function MoreRow({ cols, more, loading, failed, onMore, total, noun, onClear, clearLabel = 'Clear filters and search' }: {
  cols: number; more: boolean; loading: boolean; failed: boolean; onMore: () => void; total: number; noun: string
  onClear?: () => void // set when filters or a search narrow the list, so an empty result can undo them
  clearLabel?: string
}) {
  const { ref, entry } = useIntersection({ rootMargin: '400px' })
  useEffect(() => { if (entry?.isIntersecting && more && !loading && !failed) onMore() }, [entry?.isIntersecting, more, loading, failed, onMore])
  return (
    <Table.Tr ref={ref}>
      <Table.Td colSpan={cols}>
        <Center py="sm" role="status">
          {failed && !loading ? (
            <Group gap="sm">
              <Text size="sm" c="red.8">Couldn’t load more {noun}. Check the server, then try again.</Text>
              <Button size="xs" variant="default" onClick={onMore}>Try again</Button>
            </Group>
          ) : more || loading ? <Group gap="xs"><Loader size="xs" /><Text size="sm" c="dimmed">Loading {noun}…</Text></Group>
            : total ? <Text size="sm" c="dimmed">All {num(total)} {noun} shown</Text>
            : (
              <Stack gap={4} align="center" py="xl">
                <IconListSearch size={22} className={classes.emptyIcon} aria-hidden />
                <Text size="sm" fw={500} mt={4}>No {noun} match</Text>
                {onClear ? (
                  <>
                    <Text size="sm" c="dimmed">Remove a filter or change the search to widen the list.</Text>
                    <Button size="xs" variant="default" mt="xs" onClick={onClear}>{clearLabel}</Button>
                  </>
                ) : <Text size="sm" c="dimmed">Nothing has been recorded yet. Sources fill this in as they run.</Text>}
              </Stack>
            )}
        </Center>
      </Table.Td>
    </Table.Tr>
  )
}
