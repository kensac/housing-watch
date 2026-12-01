import { Anchor, Button, Group, Select, Stack, Text, Timeline } from '@mantine/core'
import { notifications } from '@mantine/notifications'
import { useState } from 'react'

import { AddTrackerRowDoc, errorMessage, LinkTrackerDoc, request, STAGE_GROUP, UnlinkTrackerDoc, type Listing, type StageStep } from '../api'
import { stageAge, when } from '../format'
import { useTracker, useTrackerRefresh } from '../hooks'
import { ApplicationBadge } from './Badges'
import { NotesEditor, StageSelect } from './TrackerEdit'

const HOW: Record<string, string> = {
  url: 'matched by its source link', address: 'matched by address', name: 'matched by building name',
  manual: 'linked by you',
}

/** A tracker row's stages as they changed, oldest first. */
function StageTimeline({ steps }: { steps: StageStep[] }) {
  return (
    <Timeline aria-label="Stage history">
      {steps.map((e, i) => (
        <Timeline.Item key={i} title={
          <Group gap="xs">
            {e.stage_to ? <ApplicationBadge s={e.stage_to} group={e.group} /> : <Text size="sm" c="dimmed">No stage</Text>}
            <Text size="xs" c="dimmed">{e.baseline ? `already set when tracking began, ${when(e.at)}` : when(e.at)}</Text>
          </Group>}>
          {i > 0 && <Text size="xs" c="dimmed">from {e.stage_from ?? 'no stage'}</Text>}
        </Timeline.Item>
      ))}
    </Timeline>
  )
}

/** The listing's tracker row (stage, its history and notes, all editable), and ways to fix or make the match. */
export function TrackerPanel({ x }: { x: Listing }) {
  const tracker = useTracker()
  const refresh = useTrackerRefresh()
  const [busy, setBusy] = useState(false)
  const run = async (fn: () => Promise<unknown>, done: string) => {
    setBusy(true)
    try {
      await fn()
      await refresh()
      notifications.show({ message: done })
    } catch (e) {
      notifications.show({ color: 'red', title: 'Couldn’t change the tracker link', message: errorMessage(e) })
    } finally {
      setBusy(false)
    }
  }
  const link = (row: string | null) => run(() => request(LinkTrackerDoc, { listing_key: x.key, row_key: row }),
    row ? 'Linked to the tracker row' : 'Marked as not in the tracker')
  const reset = () => run(() => request(UnlinkTrackerDoc, { listing_key: x.key }), 'Back to automatic matching')
  const add = () => run(() => request(AddTrackerRowDoc, { listing_key: x.key, status: 'To Apply' }), 'Added to the tracker')
  const rows = tracker.data?.rows ?? []
  const row = rows.find((r) => r.property === x.tracker_row)
  const [relinking, setRelinking] = useState(false)
  const age = x.application_group !== 'done' ? stageAge(x.application_since, x.application_since_baseline) : null
  return (
    <Stack gap="sm">
      {x.tracker_row ? (
        <>
          <Text size="xs" c="dimmed">
            Tracker row <Text span inherit fw={500} c="var(--mantine-color-text)">{x.tracker_row}</Text>, {HOW[x.tracker_match ?? ''] ?? 'matched'}
          </Text>
          {row ? (
            <>
              <Group gap="sm" align="center">
                <StageSelect row={row} />
                <Text size="sm" c="dimmed">{[age, x.application_group && STAGE_GROUP[x.application_group]].filter(Boolean).join(' · ')}</Text>
              </Group>
              <NotesEditor key={`${row.row_key}:${row.notes ?? ''}`} row={row} />
              {row.events.length > 1 && <StageTimeline steps={row.events} />}
            </>
          ) : x.application_notes && <Text size="sm" style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{x.application_notes}</Text>}
        </>
      ) : (
        <Group gap="xs">
          <Text size="sm" c="dimmed">Not in your tracker.</Text>
          <Button size="xs" disabled={busy} onClick={add}>Add to tracker</Button>
        </Group>
      )}
      {x.tracker_row && !relinking ? (
        <Anchor component="button" type="button" size="xs" c="dimmed" ta="left" onClick={() => setRelinking(true)}>Change the linked row</Anchor>
      ) : (
        <Group gap="xs" align="flex-end">
          <Select size="xs" w={300} label={x.tracker_row ? 'Link to a different row' : 'Or link an existing row'} placeholder="Pick a row" searchable
            disabled={busy || !rows.length}
            data={rows.map((r) => ({ value: r.row_key, label: `${r.property}${r.stage ? ` · ${r.stage}` : ''}` }))}
            value={null} onChange={(v) => v && link(v)} nothingFoundMessage="No row matches" />
          {x.tracker_row && x.tracker_match !== 'manual' && (
            <Button size="xs" variant="default" disabled={busy} onClick={() => link(null)}>Not this row</Button>
          )}
          {x.tracker_match === 'manual' && <Button size="xs" variant="default" disabled={busy} onClick={reset}>Use automatic match</Button>}
        </Group>
      )}
    </Stack>
  )
}
