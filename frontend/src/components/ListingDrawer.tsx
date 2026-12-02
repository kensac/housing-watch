import { Anchor, Badge, Button, Drawer, Group, Loader, Stack, Table, Text, Timeline, Title } from '@mantine/core'
import { IconDownload, IconExternalLink } from '@tabler/icons-react'
import { useQuery } from '@tanstack/react-query'
import { useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'

import { BOROUGH, changes, KIND, request, SIZE, type Event } from '../api'
import { graphql } from '../gql'
import type { ListingQuery } from '../gql/graphql'
import { commute, date, money, pct, place, range, when } from '../format'
import { useMotion } from '../hooks'
import { EventBadge, SizeBadge, StatusBadge, VerdictBadge } from './Badges'
import classes from './ListingDrawer.module.css'
import { Loading, LoadError } from './State'
import { TrackerPanel } from './TrackerPanel'

const ListingDoc = graphql(`
  query Listing($key: ID!) {
    listing(key: $key) {
      summary { ...ListingFields } notes ext_id last_seen household pdfs
      units { size unit_no rent ami set_aside available bands { household income_min income_max } verdict reason chart_year }
      events { ...EventFields }
    }
  }
`)

const ApplicationsDoc = graphql(`
  query ListingApplications($key: ID!) {
    listingApplications(key: $key) { ready pdfs { n url form error } }
  }
`)

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return <div className={classes.fact}><Text size="xs" c="dimmed">{label}</Text><Text size="sm" fw={500} style={{ overflowWrap: 'anywhere' }}>{children}</Text></div>
}

/** A titled part of the drawer; sections are separated by space alone. */
function Section({ title, right, children }: { title: ReactNode; right?: ReactNode; children: ReactNode }) {
  return (
    <Stack gap="xs">
      <Group justify="space-between" gap="xs"><Title order={2}>{title}</Title>{right}</Group>
      {children}
    </Stack>
  )
}

type DrawerUnit = NonNullable<ListingQuery['listing']>['units'][number]

/** The units, identical ones (a source listing two unnumbered apartments at one rent) folded into one row with
 * their count, in the source's order. */
function grouped(units: DrawerUnit[]): { u: DrawerUnit; n: number }[] {
  const out = new Map<string, { u: DrawerUnit; n: number }>()
  for (const u of units) {
    const k = JSON.stringify(u)
    const g = out.get(k)
    if (g) g.n += 1
    else out.set(k, { u, n: 1 })
  }
  return [...out.values()]
}

const URL_RE = /(https?:\/\/[^\s<>()]+[^\s<>().,;:!?'"])/

/** A source's free text, its links clickable. */
function Linked({ text }: { text: string }) {
  return text.split(URL_RE).map((part, i) => (i % 2
    ? <Anchor key={i} href={part} target="_blank" rel="noopener noreferrer" inherit style={{ overflowWrap: 'anywhere' }}>{part}</Anchor>
    : part))
}

/** One unit: size and tags, rent, AMI, the income band for each household size (yours in bold), and its verdict. */
function UnitRow({ u, n, household }: { u: DrawerUnit; n: number; household: number }) {
  // the ad prints an older HUD chart, so the verdict was taken on the current one; criteria.py words that reason
  // "eligible on 2026 limits (ad prints 2025 limits: ...)", and no other unit reason says "limits"
  const rechecked = u.reason.includes('limits')
  return (
    <Table.Tr opacity={u.verdict === 'excluded' ? 0.55 : 1}>
      <Table.Td>
        <Group gap={4}>
          <SizeBadge s={u.size} />{u.unit_no && <Text size="sm">#{u.unit_no}</Text>}
          {n > 1 && <Text size="sm" c="dimmed" aria-label={`${n} identical units`}>×{n}</Text>}
          {u.set_aside && <Badge color="orange">{u.set_aside}</Badge>}
          {u.available === false && <Badge variant="default" c="dimmed">Rented</Badge>}
          {u.chart_year && <Badge variant={rechecked ? 'light' : 'default'} color="orange" c={rechecked ? undefined : 'dimmed'}>{u.chart_year} chart</Badge>}
        </Group>
      </Table.Td>
      <Table.Td ta="right">{money(u.rent)}</Table.Td>
      <Table.Td ta="right">{u.ami ? pct(u.ami) : '—'}</Table.Td>
      <Table.Td>
        {u.bands.length ? u.bands.map(({ household: h, income_min: lo, income_max: hi }) => (
          <Text key={h} size="xs" fw={h === household ? 600 : 400} c={h === household ? undefined : 'dimmed'}>
            {h}p {lo == null ? '?' : money(lo)}–{hi == null ? '?' : money(hi)}{h === household ? ' (you)' : ''}
          </Text>
        )) : <Text size="xs" c="dimmed">No income table</Text>}
      </Table.Td>
      <Table.Td><Group gap={6} wrap="nowrap"><VerdictBadge v={u.verdict} />{(u.verdict !== 'eligible' || rechecked) && <Text size="xs" c="dimmed">{u.reason}</Text>}</Group></Table.Td>
    </Table.Tr>
  )
}

function ApplicationsPanel({ k }: { k: string }) {
  const q = useQuery({ queryKey: ['applications', k], queryFn: () => request(ApplicationsDoc, { key: k }).then((d) => d.listingApplications) })
  if (q.isLoading) return <Group gap="xs" role="status"><Loader size="xs" /><Text size="sm" c="dimmed">Checking the application PDF…</Text></Group>
  if (q.error) return <LoadError what="the application PDFs" error={q.error} retry={() => q.refetch()} />
  if (!q.data?.pdfs.length) return <Text size="sm" c="dimmed">No application PDF is linked from this listing.</Text>
  return (
    <Stack gap="xs">
      {q.data.pdfs.map((p) => (
        <Group key={p.n} justify="space-between" gap="xs">
          <Text size="sm" fw={500} truncate miw={0} title={p.error ?? undefined}>
            {p.form ?? (p.error ? 'The PDF link failed' : 'Not a form housing-watch can fill')}
          </Text>
          <Group gap="xs" wrap="nowrap">
            <Button size="xs" variant="default" component="a" href={p.url} target="_blank" rel="noopener noreferrer">Open blank PDF</Button>
            {p.form && q.data.ready && (
              <Button size="xs" component="a" href={`/api/listing/application?${new URLSearchParams({ key: k, n: String(p.n) })}`} download
                leftSection={<IconDownload size={14} aria-hidden />}>
                Download filled PDF
              </Button>
            )}
          </Group>
        </Group>
      ))}
      <Text size="xs" c="dimmed">
        {q.data.ready
          ? 'Filled from your applicant file, signed and dated today. The SSN is left blank for you to write in.'
          : 'To fill known forms, set HW_APPLICANT_FILE on the server.'}
      </Text>
    </Stack>
  )
}

// the newest events show; the rest wait behind "Show all", so a listing that changed weekly still opens short
const RECENT_EVENTS = 4

/** A listing's events, newest first. */
function History({ events }: { events: Event[] }) {
  const [all, setAll] = useState(false)
  if (!events.length) return <Text size="sm" c="dimmed">No events recorded for this listing yet.</Text>
  const shown = all ? events : events.slice(0, RECENT_EVENTS)
  return (
    <Stack gap="xs">
      <Timeline>
        {shown.map((e) => (
          <Timeline.Item key={e.id} title={<Group gap="xs"><EventBadge t={e.type} baseline={e.baseline} /><Text size="xs" c="dimmed">{when(e.at)}{e.notified ? ' · mailed' : ''}</Text></Group>}>
            {changes(e).length
              ? changes(e).map((c) => <Text key={c} size="sm" c="dimmed">{c}</Text>)
              : e.summary && <Text size="sm" c="dimmed">{e.summary}</Text>}
          </Timeline.Item>
        ))}
      </Timeline>
      {events.length > RECENT_EVENTS && (
        <Anchor component="button" type="button" size="sm" ta="left" onClick={() => setAll(!all)}>
          {all ? 'Show fewer' : `Show all ${events.length}`}
        </Anchor>
      )}
    </Stack>
  )
}

/** One listing: facts, every unit with your income band, application PDFs, notes and history. */
export function ListingDrawer({ k, onClose }: { k: string | null; onClose: () => void }) {
  const q = useQuery({ queryKey: ['listing', k], queryFn: () => request(ListingDoc, { key: k! }).then((d) => d.listing), enabled: Boolean(k) })
  const motion = useMotion()
  const d = q.data
  const x = d?.summary
  return (
    <Drawer opened={Boolean(k)} onClose={onClose} position="right" size="xl" transitionProps={motion}
      closeButtonProps={{ 'aria-label': 'Close listing' }} classNames={{ header: classes.header, body: classes.body }}
      title={x ? (
        <Stack gap={4}>
          <Text className={classes.title}>{x.title}</Text>
          {(x.address || x.borough) && <Text size="sm" c="dimmed">{place('', x.address, x.borough && BOROUGH[x.borough]).join(' · ')}</Text>}
        </Stack>
      ) : 'Listing'}>
      {q.isLoading && <Loading rows={8} label="Loading the listing…" />}
      {q.error && <LoadError what="this listing" error={q.error} retry={() => q.refetch()} />}
      {d && x && (
        <Stack gap="xl">
          <Stack gap="sm">
            <Group gap="sm" justify="space-between" wrap="nowrap" align="flex-start">
              <Group gap={10} miw={0}>
                <VerdictBadge v={x.verdict} />
                <StatusBadge s={x.status} />
                <Text size="sm" c="dimmed" translate="no">{x.source} · {KIND[x.kind]}</Text>
                {x.senior_only && <Badge color="orange">Seniors only</Badge>}
                {x.outside_nyc && <Badge color="orange">Outside NYC</Badge>}
              </Group>
              {x.url && (
                <Button size="xs" component="a" href={x.url} target="_blank" rel="noopener noreferrer" style={{ flex: 'none' }}
                  rightSection={<IconExternalLink size={14} aria-hidden />}>View on source site</Button>
              )}
            </Group>
            <Text size="sm">{x.verdict === 'eligible' ? `${x.eligible_units} of ${x.units} units fit your profile.` : x.reason}</Text>
            {x.copy_of && (
              <Text size="sm" c="dimmed">An aggregator’s copy of <Anchor component={Link} to={`?${new URLSearchParams({ open: x.copy_of })}`} inherit>the real posting</Anchor>, which stands for it in lists and the digest.</Text>
            )}
            {x.copies.length > 0 && (
              <Text size="sm" c="dimmed">Also listed by {x.copies.map((k, i) => (
                <span key={k}>{i > 0 && ', '}<Anchor component={Link} to={`?${new URLSearchParams({ open: k })}`} inherit translate="no">{k.split(':')[0]}</Anchor></span>
              ))}.</Text>
            )}
          </Stack>

          <div className={classes.facts}>
            <Fact label="Rent (fits you)">{range(x.rent_min, x.rent_max, money)}</Fact>
            <Fact label="Sizes">{x.sizes.length ? x.sizes.map((z) => SIZE[z]).join(', ') : '—'}</Fact>
            <Fact label="AMI">{range(x.ami_min, x.ami_max, pct)}</Fact>
            <Fact label="Commute">{commute(x.commute, x.commute_route)}</Fact>
            <Fact label="Deadline">{date(x.deadline)}</Fact>
            {x.gone_since && <Fact label="Removed">{when(x.gone_since)}</Fact>}
          </div>

          <Section title={<>Units <Text span c="dimmed" fw={400}>{d.units.length}</Text></>}>
            {d.units.length ? (
              <Table.ScrollContainer minWidth={560}>
                <Table tabularNums fz="sm" verticalSpacing={6} aria-label="Units">
                  <Table.Thead>
                    <Table.Tr><Table.Th>Unit</Table.Th><Table.Th ta="right">Rent</Table.Th><Table.Th ta="right">AMI</Table.Th><Table.Th>Income band</Table.Th><Table.Th>Verdict</Table.Th></Table.Tr>
                  </Table.Thead>
                  <Table.Tbody>
                    {grouped(d.units).map(({ u, n }, i) => <UnitRow key={i} u={u} n={n} household={d.household} />)}
                  </Table.Tbody>
                </Table>
              </Table.ScrollContainer>
            ) : <Text size="sm" c="dimmed">The source publishes no unit details for this listing; check the source site for rents and sizes.</Text>}
          </Section>

          <Section title="Your application"><TrackerPanel x={x} /></Section>

          {d.pdfs.length > 0 && <Section title="Application forms"><ApplicationsPanel k={x.key} /></Section>}

          {d.notes && (
            <Section title="From the source">
              <Text size="sm" style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}><Linked text={d.notes} /></Text>
            </Section>
          )}

          <Section title="History"><History events={d.events} /></Section>

          <Text size="xs" c="dimmed" className={classes.footer}>
            First seen {when(x.first_seen)} · changed {when(x.last_changed)} · last seen {when(d.last_seen)} · <span translate="no">{x.key}</span>
          </Text>
        </Stack>
      )}
    </Drawer>
  )
}
