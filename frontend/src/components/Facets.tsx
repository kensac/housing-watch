import { Button, Checkbox, Group, Loader, NumberInput, Popover, ScrollArea, Stack, Text, TextInput, UnstyledButton } from '@mantine/core'
import { IconChevronDown, IconSearch, IconX } from '@tabler/icons-react'
import { useQuery } from '@tanstack/react-query'
import { useState, type ReactNode } from 'react'

import { request, ValuesDoc, type Field, type Page } from '../api'
import { FACETS, OP, RECENT, type Spec } from '../facets'
import { getCond, pageFilter, setCond, type Json } from '../filters'
import { money, num } from '../format'
import { useMeta, useMotion } from '../hooks'
import classes from './Facets.module.css'

interface Props { page: Page; filter: unknown; q: string; gone: boolean; onChange: (filter: unknown) => void }

/** The page's filter buttons, in a row. */
export function Facets({ page, filter, q, gone, onChange }: Props) {
  const fields = useMeta().data?.pages[page].fields ?? []
  return FACETS[page].map((spec) => {
    const field = fields.find((f) => f.name === spec.field)
    if (!field) return null
    const value = getCond(filter, field.path, OP[spec.kind])
    const set = (v: Json | undefined) => onChange(setCond(filter, field.path, OP[spec.kind], v))
    const label = spec.label ?? field.label
    if (spec.kind === 'pick') {
      return <PickFacet key={spec.field} page={page} field={field} label={label} filter={filter} q={q} gone={gone}
        value={Array.isArray(value) ? value.filter((x): x is string => typeof x === 'string') : []} set={set} />
    }
    if (spec.kind === 'max') {
      return <MaxFacet key={spec.field} label={label} spec={spec} value={typeof value === 'number' ? value : null} set={set} />
    }
    return <RecentFacet key={spec.field} label={label} value={value} set={set} />
  })
}

/** A filter button: its name, or once set, what it holds; the popover below edits it. */
function Facet({ label, summary, onClear, onOpen, children, width = 260 }: {
  label: string; summary: string | null; onClear: () => void; onOpen?: () => void
  children: (close: () => void) => ReactNode; width?: number
}) {
  const [opened, setOpenedState] = useState(false)
  const motion = useMotion()
  const setOpened = (o: boolean) => { setOpenedState(o); if (o) onOpen?.() }
  const close = () => setOpened(false)
  return (
    <Popover opened={opened} onChange={setOpened} position="bottom-start" trapFocus returnFocus transitionProps={motion} width={width}>
      <Popover.Target>
        <UnstyledButton className={classes.facet} data-set={summary !== null || undefined} data-open={opened || undefined}
          onClick={() => setOpened(!opened)} aria-haspopup="dialog" aria-expanded={opened}
          aria-label={summary ? `${label}: ${summary}` : `Filter by ${label.toLowerCase()}`}>
          <span className={classes.name}>{label}</span>
          {summary && <span className={classes.value}>{summary}</span>}
          <IconChevronDown size={14} className={classes.chevron} aria-hidden />
        </UnstyledButton>
      </Popover.Target>
      <Popover.Dropdown p={0} aria-label={`Filter by ${label.toLowerCase()}`}>
        <Group justify="space-between" className={classes.head}>
          <Text size="sm" fw={600}>{label}</Text>
          {summary && (
            <UnstyledButton className={classes.clear} onClick={() => { onClear(); close() }}>
              <IconX size={12} aria-hidden />Clear
            </UnstyledButton>
          )}
        </Group>
        {children(close)}
      </Popover.Dropdown>
    </Popover>
  )
}

// a source has dozens of values; past this many the list gets a search box
const SEARCH_FROM = 8

/** Pick any of a field's values, each with how many rows it would keep under the other filters. */
function PickFacet({ page, field, label, filter, q, gone, value, set }: {
  page: Page; field: Field; label: string; filter: unknown; q: string; gone: boolean; value: string[]; set: (v: Json | undefined) => void
}) {
  const meta = useMeta().data!
  const [looked, setLooked] = useState(false) // counts load once someone opens the facet
  const [find, setFind] = useState('')
  // the picks, ahead of the URL: a second click before the first has landed in the URL must not drop the first
  const [picked, setPicked] = useState(value)
  const [seen, setSeen] = useState(value)
  if (seen.join() !== value.join()) { setSeen(value); setPicked(value) } // the URL moved under us (Back, a view)
  const others = setCond(filter, field.path, 'in', undefined)
  const counts = useQuery({
    queryKey: ['values', page, field.name, others, q, gone],
    queryFn: () => request(ValuesDoc, { field: field.name, filter: pageFilter(page, others, meta), q, show_gone: gone }).then((d) => d.values.counts),
    enabled: looked,
  })
  const labelOf = (v: string) => field.choices.find((c) => c.name === v)?.label ?? counts.data?.find((c) => c.value === v)?.label ?? v
  const summary = !value.length ? null : value.length <= 2 ? value.map(labelOf).join(', ') : `${labelOf(value[0])} +${value.length - 1}`
  const opts = (counts.data ?? field.choices.map((c) => ({ value: c.name, label: c.label, count: null as number | null })))
    .flatMap((c) => (c.value === null ? [] : [{ value: c.value, label: c.label, count: c.count }]))
  // a value picked earlier stays listed even when the other filters leave none of it
  for (const v of value) if (!opts.some((o) => o.value === v)) opts.push({ value: v, label: labelOf(v), count: 0 })
  const shown = find ? opts.filter((o) => o.label.toLowerCase().includes(find.toLowerCase())) : opts
  return (
    <Facet label={label} summary={summary} onClear={() => set(undefined)} onOpen={() => setLooked(true)}>
      {() => (
        <>
          {opts.length > SEARCH_FROM && (
            <TextInput size="xs" mx="sm" mb={6} placeholder={`Find a ${label.toLowerCase()}…`} value={find} data-autofocus
              leftSection={<IconSearch size={14} aria-hidden />} onChange={(e) => setFind(e.currentTarget.value)} aria-label={`Find a ${label.toLowerCase()}`} />
          )}
          {counts.isLoading && !field.choices.length ? (
            <Group gap="xs" px="sm" py="xs" role="status"><Loader size="xs" /><Text size="sm" c="dimmed">Loading…</Text></Group>
          ) : (
            <ScrollArea.Autosize mah={300} type="auto">
              <Checkbox.Group value={picked} aria-label={label} onChange={(v) => {
                const ordered = opts.map((o) => o.value).filter((x) => v.includes(x)) // the field's order, not the click order
                setPicked(ordered)
                set(ordered.length ? ordered : undefined)
              }}>
                <Stack gap={0} pb={6}>
                  {shown.map((o) => (
                    <Checkbox key={o.value} value={o.value} classNames={{ root: classes.option, body: classes.optionBody, labelWrapper: classes.optionLabel }}
                      label={<><span>{o.label}</span>{o.count != null && <span className={classes.count}>{num(o.count)}</span>}</>} />
                  ))}
                  {shown.length === 0 && <Text size="sm" c="dimmed" px="sm" py="xs">{find ? 'Nothing matches.' : 'No values under the other filters.'}</Text>}
                </Stack>
              </Checkbox.Group>
            </ScrollArea.Autosize>
          )}
        </>
      )}
    </Facet>
  )
}

const fmt = (unit: 'money' | 'minutes', v: number) => (unit === 'money' ? money(v) : `${num(v)} min`)

/** An upper bound: one of the steps, or a typed amount. */
function MaxFacet({ label, spec, value, set }: {
  label: string; spec: Extract<Spec, { kind: 'max' }>; value: number | null; set: (v: Json | undefined) => void
}) {
  const [typed, setTyped] = useState<string | number>(value ?? '')
  return (
    <Facet label={label} summary={value == null ? null : `≤ ${fmt(spec.unit, value)}`} onClear={() => { setTyped(''); set(undefined) }}>
      {(close) => (
        <Stack gap="xs" px="sm" pb="sm">
          <Group gap={6}>
            {spec.steps.map((s) => (
              <UnstyledButton key={s} className={classes.step} data-on={value === s || undefined} onClick={() => { setTyped(s); set(s); close() }}>
                {fmt(spec.unit, s)}
              </UnstyledButton>
            ))}
          </Group>
          <form onSubmit={(e) => { e.preventDefault(); if (typeof typed === 'number') { set(typed); close() } }}>
            <Group gap={6} align="flex-end" wrap="nowrap">
              <NumberInput size="xs" label="Or at most" flex={1} min={0} allowNegative={false} thousandSeparator=","
                prefix={spec.unit === 'money' ? '$' : undefined} suffix={spec.unit === 'minutes' ? ' min' : undefined}
                value={typed} onChange={setTyped} data-autofocus />
              <Button size="xs" type="submit" disabled={typeof typed !== 'number'}>Apply</Button>
            </Group>
          </form>
        </Stack>
      )}
    </Facet>
  )
}

const isRecent = (v: unknown): v is { amount: number; unit: string } =>
  typeof v === 'object' && v !== null && 'amount' in v && 'unit' in v

/** A window back from now. */
function RecentFacet({ label, value, set }: { label: string; value: unknown; set: (v: Json | undefined) => void }) {
  const on = isRecent(value) ? RECENT.find((r) => r.amount === value.amount && r.unit === value.unit) : undefined
  const summary = !isRecent(value) ? null : on ? on.label : `Last ${num(value.amount)} ${value.unit}`
  return (
    <Facet label={label} summary={summary} onClear={() => set(undefined)} width={200}>
      {(close) => (
        <Stack gap={0} pb={6}>
          {RECENT.map((r) => (
            <UnstyledButton key={r.label} className={classes.choice} data-on={on === r || undefined}
              onClick={() => { set({ amount: r.amount, unit: r.unit }); close() }}>{r.label}</UnstyledButton>
          ))}
        </Stack>
      )}
    </Facet>
  )
}
