import 'maplibre-gl/dist/maplibre-gl.css'

import { Group, Loader, Text, useComputedColorScheme } from '@mantine/core'
import { useInfiniteQuery } from '@tanstack/react-query'
import type { FeatureCollection, Point as GeoPoint } from 'geojson'
import { LngLatBounds, Map as MapLibre, NavigationControl, Popup, setWorkerUrl, type GeoJSONSource, type MapLayerMouseEvent } from 'maplibre-gl'
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url'
import { useEffect, useMemo, useRef } from 'react'

import { request, type ListingFilterInput, type Verdict } from '../api'
import { graphql } from '../gql'
import type { MapPointsQuery } from '../gql/graphql'
import { money, num, range } from '../format'
import classes from './ListingMap.module.css'

// MapLibre decodes tiles in a worker; bundled as an asset, its URL has to be handed over
setWorkerUrl(workerUrl)

// The map reads the list's own query in the API's largest pages (web/schema.MAX_FIRST), since it shows every
// match at once: a few thousand points at most.
const PAGE = 500

const MapPointsDoc = graphql(`
  query MapPoints($filter: ListingFilterInput, $q: String! = "", $show_gone: Boolean! = false, $first: Int!, $after: String) {
    listings(filter: $filter, q: $q, show_gone: $show_gone, first: $first, after: $after) {
      edges { node { key title address lat lon verdict status rent_min rent_max } }
      page_info { has_next_page end_cursor }
      total
    }
  }
`)

type Point = MapPointsQuery['listings']['edges'][number]['node']
type Pins = FeatureCollection<GeoPoint, { key: string; title: string; sub: string; verdict: Verdict; gone: boolean }>
type Scheme = 'light' | 'dark'

// OpenFreeMap's vector styles (free, no key): quiet greys that leave the colour to the pins
const STYLE: Record<Scheme, string> = {
  light: 'https://tiles.openfreemap.org/styles/positron',
  dark: 'https://tiles.openfreemap.org/styles/dark',
}
const NYC: [number, number] = [-73.95, 40.7128] // New York City as a whole, until there are points to frame
const CITY_ZOOM = 10
const STREET_ZOOM = 15 // the closest framing a handful of points gets
const SOURCE = 'listings'
const LAYER = 'listing-pins'

// pins take the app's verdict colours; GL cannot read CSS variables, so they are resolved for the scheme in use
const VERDICT_VAR: Record<Verdict, Record<Scheme, string>> = {
  eligible: { light: '--mantine-color-green-7', dark: '--mantine-color-green-5' },
  possible: { light: '--mantine-color-orange-6', dark: '--mantine-color-orange-5' },
  excluded: { light: '--mantine-color-gray-5', dark: '--mantine-color-dark-2' },
}
const cssVar = (name: string) => getComputedStyle(document.documentElement).getPropertyValue(name).trim()

function toPins(points: Point[]): Pins {
  return {
    type: 'FeatureCollection',
    features: points.map((p, i) => {
      const rent = range(p.rent_min, p.rent_max, money)
      return {
        type: 'Feature', id: i, geometry: { type: 'Point', coordinates: [p.lon!, p.lat!] },
        properties: {
          key: p.key, title: p.title, verdict: p.verdict, gone: p.status === 'gone',
          sub: [p.status === 'gone' ? 'Removed' : null, p.address, rent === '—' ? null : rent].filter(Boolean).join(' · '),
        },
      }
    }),
  }
}

/** What a pin says on hover: the title, then address and rent. Text nodes only, never HTML from the data. */
function label(title: string, sub: string): HTMLElement {
  const el = document.createElement('div')
  const t = document.createElement('div')
  t.className = classes.tipTitle
  t.textContent = title
  el.append(t)
  if (sub) {
    const s = document.createElement('div')
    s.className = classes.tipSub
    s.textContent = sub
    el.append(s)
  }
  return el
}

/** The pins' source and layer; a new style drops both, so this runs on every style load. */
function addPins(m: MapLibre, pins: Pins, scheme: Scheme) {
  if (m.getSource(SOURCE)) return
  m.addSource(SOURCE, { type: 'geojson', data: pins })
  const colour = (v: Verdict) => cssVar(VERDICT_VAR[v][scheme])
  m.addLayer({
    id: LAYER, type: 'circle', source: SOURCE,
    // eligible on top; a removed listing's pin under every listed one
    layout: { 'circle-sort-key': ['case', ['get', 'gone'], 0, ['match', ['get', 'verdict'], 'eligible', 3, 'possible', 2, 1]] },
    paint: {
      'circle-color': ['match', ['get', 'verdict'], 'eligible', colour('eligible'), 'possible', colour('possible'), colour('excluded')],
      // the open listing's pin (feature-state `open`, set by mark) is larger and ringed in the text colour
      'circle-radius': ['interpolate', ['linear'], ['zoom'],
        CITY_ZOOM, ['case', ['boolean', ['feature-state', 'open'], false], 8, 4.5],
        STREET_ZOOM, ['case', ['boolean', ['feature-state', 'open'], false], 11, 7]],
      'circle-stroke-width': ['case', ['boolean', ['feature-state', 'open'], false], 2.5, 1],
      'circle-stroke-color': ['case', ['boolean', ['feature-state', 'open'], false], cssVar('--mantine-color-text'), cssVar('--mantine-color-body')],
      // a removed listing's pin is faded, as its row is in the list, unless it is the open one
      'circle-opacity': ['case', ['boolean', ['feature-state', 'open'], false], 0.95, ['get', 'gone'], 0.3, ['match', ['get', 'verdict'], 'excluded', 0.6, 0.95]],
      'circle-stroke-opacity': ['case', ['boolean', ['feature-state', 'open'], false], 1, ['get', 'gone'], 0.5, 1],
    },
  })
}

/** Mark the open listing's pin, and only it. */
function mark(m: MapLibre, pins: Pins, open: string | null) {
  if (!m.getSource(SOURCE)) return
  m.removeFeatureState({ source: SOURCE })
  const f = pins.features.find((x) => x.properties.key === open)
  if (f?.id != null) m.setFeatureState({ source: SOURCE, id: f.id }, { open: true })
}

/** Every listing the list's filter and search match, as pins coloured by verdict; a pin opens its listing. */
export default function ListingMap({ filter, q, gone, open, onOpen }: {
  filter: ListingFilterInput; q: string; gone: boolean; open: string | null; onOpen: (key: string) => void
}) {
  const scheme = useComputedColorScheme('light')
  const box = useRef<HTMLDivElement>(null)
  const map = useRef<MapLibre | null>(null)
  // what the map's own callbacks read: they outlive renders, so they go through refs
  const pins = useRef<Pins>(toPins([]))
  const openRef = useRef(open)
  const onOpenRef = useRef(onOpen)
  const schemeRef = useRef(scheme)
  useEffect(() => { onOpenRef.current = onOpen }, [onOpen])

  const q2 = useInfiniteQuery({
    queryKey: ['map-points', filter, q, gone],
    queryFn: ({ pageParam }) => request(MapPointsDoc, { filter, q, show_gone: gone, first: PAGE, after: pageParam }).then((d) => d.listings),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => (last.page_info.has_next_page ? last.page_info.end_cursor : null),
  })
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = q2
  useEffect(() => { if (hasNextPage && !isFetchingNextPage) fetchNextPage() }, [hasNextPage, isFetchingNextPage, fetchNextPage])
  const placed = useMemo(
    () => (q2.data?.pages.flatMap((p) => p.edges.map((e) => e.node)) ?? []).filter((p) => p.lat != null && p.lon != null),
    [q2.data],
  )
  const total = q2.data?.pages[0]?.total ?? 0
  const loading = q2.isLoading || Boolean(hasNextPage)

  // the map, once
  useEffect(() => {
    if (!box.current) return
    const m = new MapLibre({
      container: box.current, style: STYLE[schemeRef.current], center: NYC, zoom: CITY_ZOOM, attributionControl: { compact: true },
    })
    m.addControl(new NavigationControl({ showCompass: false }), 'top-right')
    m.on('style.load', () => { addPins(m, pins.current, schemeRef.current); mark(m, pins.current, openRef.current) })
    const tip = new Popup({ closeButton: false, closeOnClick: false, offset: 10, className: classes.tip, maxWidth: '280px' })
    m.on('mousemove', LAYER, (e: MapLayerMouseEvent) => {
      const f = e.features?.[0]
      if (!f || f.geometry.type !== 'Point') return
      m.getCanvas().style.cursor = 'pointer'
      tip.setLngLat(f.geometry.coordinates as [number, number]).setDOMContent(label(String(f.properties.title), String(f.properties.sub ?? ''))).addTo(m)
    })
    m.on('mouseleave', LAYER, () => { m.getCanvas().style.cursor = ''; tip.remove() })
    m.on('click', LAYER, (e: MapLayerMouseEvent) => {
      const k = e.features?.[0]?.properties.key
      if (typeof k === 'string') onOpenRef.current(k)
    })
    map.current = m
    return () => { m.remove(); map.current = null }
  }, [])

  // the style follows the colour scheme (its load re-adds the pins in the scheme's colours)
  useEffect(() => {
    if (schemeRef.current === scheme) return
    schemeRef.current = scheme
    map.current?.setStyle(STYLE[scheme])
  }, [scheme])

  // the pins, replaced when the matches change; the view frames them once all have loaded
  useEffect(() => {
    const m = map.current
    if (!m || loading) return
    pins.current = toPins(placed)
    ;(m.getSource(SOURCE) as GeoJSONSource | undefined)?.setData(pins.current)
    mark(m, pins.current, openRef.current)
    if (placed.length) {
      const b = new LngLatBounds()
      for (const p of placed) b.extend([p.lon!, p.lat!])
      m.fitBounds(b, { padding: 40, maxZoom: STREET_ZOOM, duration: 0 })
    }
  }, [placed, loading])

  // the open listing's pin stands out
  useEffect(() => {
    openRef.current = open
    if (map.current) mark(map.current, pins.current, open)
  }, [open])

  const unplaced = total - placed.length
  return (
    <div className={classes.wrap}>
      <div ref={box} className={classes.map} role="region" aria-label="Map of the listings" />
      <div className={classes.legend}>
        {loading ? (
          <Group gap={6} wrap="nowrap"><Loader size={12} /><Text size="xs">Placing listings…</Text></Group>
        ) : (
          <Group gap="sm" wrap="nowrap">
            <span className={classes.key}><i data-v="eligible" />Eligible</span>
            <span className={classes.key}><i data-v="possible" />Possible</span>
            <span className={classes.key}><i data-v="excluded" />Excluded</span>
            {placed.some((p) => p.status === 'gone') && <span className={classes.key}><i data-v="gone" />Removed</span>}
            {unplaced > 0 && <Text size="xs" c="dimmed" title="Listings with no address, or one not placed yet">{num(unplaced)} not on the map</Text>}
          </Group>
        )}
      </div>
    </div>
  )
}
