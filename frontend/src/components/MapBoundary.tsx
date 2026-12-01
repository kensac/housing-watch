import { Button, Center, Stack, Text } from '@mantine/core'
import { Component, type ReactNode } from 'react'

/** The map's own failure (its code did not load, or WebGL is off) stays in the map's pane; the list still works. */
export class MapBoundary extends Component<{ children: ReactNode }, { failed: boolean; noGl: boolean }> {
  state = { failed: false, noGl: false }

  static getDerivedStateFromError(e: unknown) {
    return { failed: true, noGl: e instanceof Error && /WebGL/i.test(e.message) }
  }

  render() {
    if (!this.state.failed) return this.props.children
    return (
      <Center h="100%" p="md">
        <Stack gap="xs" align="center" maw={320}>
          <Text size="sm" fw={500}>{this.state.noGl ? 'This browser can’t draw the map' : 'Couldn’t load the map'}</Text>
          <Text size="sm" c="dimmed" ta="center">
            {this.state.noGl
              ? 'The map needs WebGL 2, which is off or missing here (often hardware acceleration in the browser’s settings). The list still works.'
              : 'The list still works. Reloading usually brings the map back.'}
          </Text>
          {!this.state.noGl && <Button size="xs" variant="default" onClick={() => window.location.reload()}>Reload</Button>}
        </Stack>
      </Center>
    )
  }
}
