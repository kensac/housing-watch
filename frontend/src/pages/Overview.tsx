import { Anchor, Card, Code, Group, SimpleGrid, Stack, Table, Text, Title } from '@mantine/core'
import { IconAlertTriangle } from '@tabler/icons-react'
import { useQuery } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'

import { BOROUGH, request, SIZE, type Status, type Verdict } from '../api'
import { graphql } from '../gql'
import { EventBadge, StatusBadge, VerdictBadge } from '../components/Badges'
import { ListingDrawer } from '../components/ListingDrawer'
import { PageHeader } from '../components/PageHeader'
import { Loading, LoadError } from '../components/State'
import { filterUrl } from '../filters'
import { ago, money, num, range, when } from '../format'
import { rowClick, useMeta, useTitle } from '../hooks'
import classes from './Overview.module.css'

const OverviewDoc = graphql(`
  query Overview {
    overview {
      matrix { verdict status count } eligible_open eligible_live new_24h new_7d baseline_24h changed_24h changed_7d
      failing last_digest pending eligible_now { ...ListingFields } recent { ...EventFields } total n_sources
      digest { subject text events }
    }
  }
`)

function Stat({ label, value, hint, to, lead }: { label: string; value: number; hint?: string; to?: string; lead?: boolean }) {
  const body = (
    <>
      <Text size="xs" c="dimmed">{label}</Text>
      <div className={classes.value}>{num(value)}</div>
      {hint && <Text size="xs" c="dimmed" lineClamp={1}>{hint}</Text>}
    </>
  )
  return to
    ? <Link to={to} className={classes.stat} data-lead={lead || undefined}>{body}</Link>
    : <div className={classes.stat} data-lead={lead || undefined}>{body}</div>
}

const openSearch = (key: string) => `?${new URLSearchParams({ open: key })}`

export function OverviewPage() {
  useTitle('Overview')
  const q = useQuery({ queryKey: ['overview'], queryFn: () => request(OverviewDoc).then((d) => d.overview), refetchInterval: 60_000 })
  const meta = useMeta()
  const [params, setParams] = useSearchParams()
  const open = params.get('open')
  if (q.error || meta.error) return <LoadError what="the overview" error={q.error ?? meta.error} retry={() => { q.refetch(); meta.refetch() }} />
  if (q.isLoading || !meta.data) return <Loading rows={12} label="Loading the overview…" />
  const o = q.data!
  const m = meta.data
  const p = m.profile
  const statuses = m.statuses.filter((s) => s !== 'gone')
  const eligibleOpen = filterUrl('listings', { verdict: { in: ['eligible'] }, status: { in: ['open'] } })
  const count = (v: Verdict, s: Status) => o.matrix.find((c) => c.verdict === v && c.status === s)?.count ?? 0
  return (
    <Stack gap="lg">
      <PageHeader title="Overview" description={<>
        Your profile: {p.household} person · {money(p.income)} · {p.sizes.map((z) => SIZE[z]).join(', ')}{p.excluded_boroughs.length ? ` · not ${p.excluded_boroughs.map((b) => BOROUGH[b]).join(', ')}` : ''}
        {' · '}{num(o.total)} listings from {num(o.n_sources)} sources
      </>} />
      {o.failing.length > 0 && (
        <div className={classes.notice} role="status">
          <IconAlertTriangle size={15} aria-hidden style={{ flex: 'none' }} />
          <span>
            <b>{o.failing.length} source{o.failing.length > 1 ? 's' : ''} failing</b>{' '}(<span translate="no">{o.failing.join(', ')}</span>);
            {' '}{o.failing.length > 1 ? 'their' : 'its'} listings may be out of date.
          </span>
          <Anchor component={Link} to="/sources" size="sm" ml="auto">See errors</Anchor>
        </div>
      )}
      <div className={classes.stats}>
        <Stat lead label="Eligible & open" value={o.eligible_open} hint={`${num(o.eligible_live)} incl. waitlist / upcoming`}
          to={eligibleOpen} />
        <Stat label="New in 24h" value={o.new_24h} hint={`${num(o.new_7d)} in 7 days${o.baseline_24h ? ` · ${num(o.baseline_24h)} first-run` : ''}`} />
        <Stat label="Changed in 24h" value={o.changed_24h} hint={`${num(o.changed_7d)} in 7 days`} />
        <Stat label="Digest pending" value={o.pending}
          hint={o.pending && o.digest && !o.digest.subject ? 'nothing to mail yet' : `last sent ${ago(o.last_digest)}`} />
        <Stat label="Sources" value={o.n_sources} hint={o.failing.length ? `${o.failing.length} failing` : 'all healthy'} to="/sources" />
        <Stat label="Listings" value={o.total} to="/listings" />
      </div>

      <SimpleGrid cols={{ base: 1, lg: 2 }} spacing="md">
        <Card>
          <Group justify="space-between" mb="sm">
            <Title order={2}>Eligible now</Title>
            {o.eligible_open > o.eligible_now.length && (
              <Anchor component={Link} to={eligibleOpen} size="sm">All {num(o.eligible_open)}</Anchor>
            )}
          </Group>
          {o.eligible_now.length ? (
            <Table.ScrollContainer minWidth={420}>
              <Table highlightOnHover tabularNums fz="sm" verticalSpacing={6} aria-label="Eligible listings">
                <Table.Tbody>
                  {o.eligible_now.map((x) => (
                    <Table.Tr key={x.key} onClick={rowClick(() => setParams({ open: x.key }))} style={{ cursor: 'pointer' }}>
                      <Table.Td>
                        <Anchor component={Link} to={openSearch(x.key)} c="inherit" size="sm" fw={500} lineClamp={1}>{x.title}</Anchor>
                        <Text size="xs" c="dimmed">{x.borough ? BOROUGH[x.borough] : '—'} · <span translate="no">{x.source}</span></Text>
                      </Table.Td>
                      <Table.Td ta="right" style={{ whiteSpace: 'nowrap' }}>{range(x.rent_min, x.rent_max, money)}</Table.Td>
                      <Table.Td><StatusBadge s={x.status} /></Table.Td>
                      <Table.Td ta="right" style={{ whiteSpace: 'nowrap' }}><Text size="xs" c="dimmed" title={when(x.last_changed)}>{ago(x.last_changed)}</Text></Table.Td>
                    </Table.Tr>
                  ))}
                </Table.Tbody>
              </Table>
            </Table.ScrollContainer>
          ) : (
            <Text size="sm" c="dimmed">
              Nothing you qualify for is open right now. New matches show up here and in the next digest;{' '}
              <Anchor component={Link} to={filterUrl('listings', { verdict: { in: ['eligible'] } })} size="sm">see every eligible listing</Anchor>.
            </Text>
          )}
        </Card>
        <Card>
          <Group justify="space-between" mb="sm">
            <Title order={2}>Recent events</Title>
            <Anchor component={Link} to="/events" size="sm">All events</Anchor>
          </Group>
          {o.recent.length ? (
            <Table.ScrollContainer minWidth={420}>
              <Table highlightOnHover fz="sm" verticalSpacing={6} aria-label="Recent events">
                <Table.Tbody>
                  {o.recent.map((e) => (
                    <Table.Tr key={e.id} onClick={e.key ? rowClick(() => setParams({ open: e.key! })) : undefined} style={{ cursor: e.key ? 'pointer' : undefined }}>
                      <Table.Td><EventBadge t={e.type} baseline={e.baseline} /></Table.Td>
                      <Table.Td w="100%">
                        {e.key
                          ? <Anchor component={Link} to={openSearch(e.key)} c="inherit" size="sm" fw={500} lineClamp={1}>{e.title ?? e.summary ?? e.source}</Anchor>
                          : <Text size="sm" lineClamp={1}>{e.title ?? e.summary ?? e.source}</Text>}
                      </Table.Td>
                      <Table.Td><VerdictBadge v={e.verdict} /></Table.Td>
                      <Table.Td ta="right" style={{ whiteSpace: 'nowrap' }}><Text size="xs" c="dimmed" title={when(e.at)}>{ago(e.at)}</Text></Table.Td>
                    </Table.Tr>
                  ))}
                </Table.Tbody>
              </Table>
            </Table.ScrollContainer>
          ) : <Text size="sm" c="dimmed">No events yet. Each source run records what is new or changed here.</Text>}
        </Card>
      </SimpleGrid>

      <SimpleGrid cols={{ base: 1, lg: 2 }} spacing="md">
        <Card>
          <Title order={2} mb="sm">Listings by verdict and status</Title>
          <Table.ScrollContainer minWidth={360}>
            <Table tabularNums fz="sm" verticalSpacing={6} aria-label="Listings by verdict and status">
              <Table.Thead>
                <Table.Tr><Table.Th>Verdict</Table.Th>{statuses.map((s) => <Table.Th key={s} ta="right" tt="capitalize">{s}</Table.Th>)}</Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {m.verdicts.map((v) => (
                  <Table.Tr key={v}>
                    <Table.Td><VerdictBadge v={v} /></Table.Td>
                    {statuses.map((s) => (
                      <Table.Td key={s} ta="right">
                        <Anchor component={Link} to={filterUrl('listings', { verdict: { in: [v] }, status: { in: [s] } })} size="sm"
                          aria-label={`${num(count(v, s))} ${v} ${s} listings`}>{num(count(v, s))}</Anchor>
                      </Table.Td>
                    ))}
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>
          </Table.ScrollContainer>
        </Card>
        <Card>
          <Group justify="space-between" mb="sm">
            <Title order={2}>Next digest</Title>
            <Text size="xs" c="dimmed" title={when(o.last_digest)}>
              {[o.digest && `${num(o.digest.events)} events`, `last sent ${ago(o.last_digest)}`].filter(Boolean).join(' · ')}
            </Text>
          </Group>
          {o.digest?.subject ? (
            <Stack gap="xs"><Text size="sm" fw={500}>{o.digest.subject}</Text>
              {o.digest.text && <Code block mah={320} style={{ overflow: 'auto', whiteSpace: 'pre-wrap' }}>{o.digest.text}</Code>}</Stack>
          ) : o.digest ? (
            <Text size="sm" c="dimmed">Nothing to mail: none of the pending events is about a listing you qualify for. The next digest run marks them read without sending.</Text>
          ) : <Text size="sm" c="dimmed">Nothing pending. The next digest collects events as sources run.</Text>}
        </Card>
      </SimpleGrid>
      <ListingDrawer k={open} onClose={() => setParams({})} />
    </Stack>
  )
}
