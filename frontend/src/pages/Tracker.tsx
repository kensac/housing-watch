import { Anchor, Badge, Group, SegmentedControl, Select, Stack, Table, Text, UnstyledButton } from '@mantine/core'
import { useDebouncedValue } from '@mantine/hooks'
import { notifications } from '@mantine/notifications'
import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'

import { errorMessage, LinkTrackerDoc, ListingsDoc, request, STAGE_GROUP, type StageGroup, type TrackerRow } from '../api'
import { VerdictBadge } from '../components/Badges'
import { ListingDrawer } from '../components/ListingDrawer'
import { PageHeader } from '../components/PageHeader'
import { Loading, LoadError } from '../components/State'
import { StageSelect } from '../components/TrackerEdit'
import { ago, minutes, num, stageAge, when } from '../format'
import { FILL } from '../layout'
import { useTitle, useTracker, useTrackerRefresh } from '../hooks'
import classes from './Tracker.module.css'

const borough = (r: TrackerRow) => r.cells.find((c) => c.name === 'Borough')?.value

/** Search listings by text and link the chosen one to this tracker row. */
function LinkListing({ row, w = 260 }: { row: TrackerRow; w?: number | string }) {
  const [search, setSearch] = useState('')
  const [q] = useDebouncedValue(search, 250)
  const refresh = useTrackerRefresh()
  const found = useQuery({
    queryKey: ['link-search', q],
    queryFn: () => request(ListingsDoc, { q, first: 20, filter: { gone_since: { empty: true } } }).then((d) => d.listings),
    enabled: q.trim().length >= 2,
  })
  const link = async (key: string | null) => {
    if (!key) return
    try {
      await request(LinkTrackerDoc, { listing_key: key, row_key: row.row_key })
      await refresh()
      notifications.show({ message: `Linked to “${row.property}”` })
    } catch (e) {
      notifications.show({ color: 'red', title: 'Couldn’t link the listing', message: errorMessage(e) })
    }
  }
  return (
    <Select size="xs" w={w} aria-label={`Link a listing to ${row.property}`} placeholder="Link a listing…" searchable
      searchValue={search} onSearchChange={setSearch} value={null} onChange={link} filter={({ options }) => options}
      data={(found.data?.edges ?? []).map(({ node: x }) => ({ value: x.key, label: `${x.title} · ${x.source}` }))}
      nothingFoundMessage={q.trim().length < 2 ? 'Type a building or address' : found.isFetching ? 'Searching…' : 'No listing matches'} />
  )
}

// a row's matched listings shown before the rest fold behind "N more": a building can match a dozen unit postings
const SHOWN_LISTINGS = 3

/** A tracker row's matched listings, the first few shown and the rest behind a toggle. */
function RowListings({ row }: { row: TrackerRow }) {
  const [all, setAll] = useState(false)
  const folds = row.listings.length > SHOWN_LISTINGS + 1 // never fold a single listing behind "1 more"
  const shown = all || !folds ? row.listings : row.listings.slice(0, SHOWN_LISTINGS)
  return (
    <>
      {shown.map((x) => (
        <Group key={x.key} gap={6} wrap="nowrap">
          <VerdictBadge v={x.verdict} />
          <Anchor component={Link} to={`?${new URLSearchParams({ open: x.key })}`} size="sm" c="inherit" lineClamp={1}>{x.title}</Anchor>
          {x.commute != null && <Text size="xs" c="dimmed">{minutes(x.commute)}</Text>}
          {x.tracker_match === 'manual' && <Badge size="xs" variant="default" c="dimmed">linked</Badge>}
        </Group>
      ))}
      {folds && (
        <Anchor component="button" type="button" size="xs" ta="left" onClick={() => setAll(!all)}>
          {all ? 'Show fewer' : `${num(row.listings.length - shown.length)} more`}
        </Anchor>
      )}
    </>
  )
}

/** Every tracker row with the listings it matched; stages are set here, unmatched rows linked by hand. */
// the board's columns, in the order work moves through them; rows with no known stage get their own
const COLUMNS: { group: StageGroup | null; title: string; hint: string }[] = [
  { group: 'your_move', title: 'Your move', hint: 'Apply, send documents, answer' },
  { group: 'their_move', title: 'Their move', hint: 'Waiting on the building or the lottery' },
  { group: 'done', title: 'Done', hint: 'An offer, or closed' },
  { group: null, title: 'No stage', hint: 'Rows whose status is not a known stage' },
]

/** One tracker row as a card: what it is, its stage and how long, its listings and notes. */
function RowCard({ r, onOpen }: { r: TrackerRow; onOpen: (key: string) => void }) {
  const age = r.group !== 'done' ? stageAge(r.stage_since, r.stage_since_baseline) : null
  const best = r.listings.find((x) => x.verdict === 'eligible') ?? r.listings[0]
  return (
    <div className={classes.card}>
      <Group justify="space-between" gap="xs" wrap="nowrap" align="flex-start">
        <Stack gap={0} miw={0}>
          {best ? (
            <UnstyledButton className={classes.cardTitle} onClick={() => onOpen(best.key)}>{r.property}</UnstyledButton>
          ) : <Text className={classes.cardTitle}>{r.property}</Text>}
          <Text size="xs" c="dimmed">
            {[borough(r), r.listings.length ? `${num(r.listings.length)} listing${r.listings.length === 1 ? '' : 's'}` : 'no listing matched'].filter(Boolean).join(' · ')}
          </Text>
        </Stack>
        {best && <VerdictBadge v={best.verdict} />}
      </Group>
      <Group gap="xs" mt="xs" wrap="nowrap">
        <StageSelect row={r} />
        {age && <Text size="xs" c="dimmed" title={when(r.stage_since)} style={{ whiteSpace: 'nowrap' }}>{age}</Text>}
      </Group>
      {r.notes && <Text size="xs" c="dimmed" lineClamp={2} mt="xs" title={r.notes}>{r.notes}</Text>}
      {!r.listings.length && <div className={classes.cardLink}><LinkListing row={r} w="100%" /></div>}
    </div>
  )
}

/** The rows in columns by whose move it is, each longest waiting first. */
function Board({ rows, onOpen }: { rows: TrackerRow[]; onOpen: (key: string) => void }) {
  const cols = COLUMNS.map((c) => ({ ...c, rows: rows.filter((r) => (r.group ?? null) === c.group) })).filter((c) => c.group || c.rows.length)
  return (
    <div className={classes.board}>
      {cols.map((c) => (
        <section key={c.title} className={classes.column} aria-label={c.title}>
          <header className={classes.columnHead}>
            <Group gap={6}><Text fw={600} size="sm">{c.title}</Text><Text size="sm" c="dimmed">{num(c.rows.length)}</Text></Group>
            <Text size="xs" c="dimmed">{c.hint}</Text>
          </header>
          <div className={classes.cards}>
            {c.rows.map((r) => <RowCard key={r.row_key} r={r} onOpen={onOpen} />)}
            {c.rows.length === 0 && <Text size="sm" c="dimmed" ta="center" py="lg">Nothing here.</Text>}
          </div>
        </section>
      ))}
    </div>
  )
}

/** Every tracker row with the listings it matched, as a board by whose move it is or as a table; stages are set
 * here, unmatched rows linked by hand. */
export function TrackerPage() {
  useTitle('Tracker')
  const q = useTracker()
  const [params, setParams] = useSearchParams()
  const open = params.get('open')
  const layout = params.get('layout') === 'table' ? 'table' : 'board'
  const put = (k: string, v: string | null) => setParams((p) => { const n = new URLSearchParams(p); if (v) n.set(k, v); else n.delete(k); return n })
  if (q.error) return <LoadError what="the tracker" error={q.error} retry={() => q.refetch()} />
  if (q.isLoading) return <Loading rows={12} label="Loading the tracker…" />
  const t = q.data!
  const unmatched = t.rows.filter((r) => !r.listings.length).length
  return (
    <Stack gap="lg" h={layout === 'board' ? FILL : undefined}>
      <PageHeader title="Tracker"
        description={<>{num(t.rows.length)} rows, longest waiting first · {num(unmatched)} not matched to a listing · changed <span title={when(t.updated)}>{ago(t.updated)}</span></>}
        right={<SegmentedControl size="xs" value={layout} onChange={(v) => put('layout', v === 'table' ? 'table' : null)} aria-label="Layout"
          data={[{ value: 'board', label: 'Board' }, { value: 'table', label: 'Table' }]} />} />
      {layout === 'board' ? <Board rows={t.rows} onOpen={(k) => put('open', k)} /> : (
      <Table.ScrollContainer minWidth={1000}>        <Table highlightOnHover fz="sm" aria-label="Tracker rows">
          <Table.Thead>
            <Table.Tr><Table.Th ta="right">Row</Table.Th><Table.Th>Property</Table.Th><Table.Th>Stage</Table.Th><Table.Th>Listings</Table.Th><Table.Th>Notes</Table.Th></Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {t.rows.length === 0 && (
              <Table.Tr><Table.Td colSpan={5}><Text size="sm" c="dimmed" ta="center" py="xl">No rows yet: add a listing from its page.</Text></Table.Td></Table.Tr>
            )}
            {t.rows.map((r) => (
              <Table.Tr key={r.row_key}>
                <Table.Td ta="right" c="dimmed" fz="xs">{r.position}</Table.Td>
                <Table.Td maw={280}>
                  <Text size="sm" fw={500}>{r.page_url ? <Anchor href={r.page_url} target="_blank" rel="noopener noreferrer" inherit c="inherit">{r.property}</Anchor> : r.property}</Text>
                  {borough(r) && <Text size="xs" c="dimmed">{borough(r)}</Text>}
                </Table.Td>
                <Table.Td>
                  <StageSelect row={r} />
                  {r.group && (
                    <Text size="xs" c="dimmed" mt={4} title={when(r.stage_since)}>
                      {[r.group !== 'done' && stageAge(r.stage_since, r.stage_since_baseline), STAGE_GROUP[r.group]].filter(Boolean).join(' · ')}
                    </Text>
                  )}
                  {r.status && r.status !== r.stage && <Text size="xs" c="dimmed">written as: {r.status}</Text>}
                </Table.Td>
                <Table.Td maw={340}>
                  {r.listings.length ? (
                    <Stack gap={4}>
                      <RowListings row={r} />
                    </Stack>
                  ) : <LinkListing row={r} />}
                </Table.Td>
                <Table.Td maw={420}><Text size="xs" c="dimmed" lineClamp={3} title={r.notes ?? undefined}>{r.notes ?? '—'}</Text></Table.Td>
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      </Table.ScrollContainer>
      )}
      <ListingDrawer k={open} onClose={() => put('open', null)} />
    </Stack>
  )
}
