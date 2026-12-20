import { Component } from 'react'
import { EmptyState } from './Controls.jsx'

/**
 * ErrorBoundary: one broken part never takes the shell (and the Pause button) down with it.
 * The shell wraps every route in one; Tile wraps its own body in one too, so a bad tile shows an error tile.
 * Props: compact (small error state for use inside a tile), resetKey (changes clear the error), children.
 */
export class ErrorBoundary extends Component {
  state = { error: null }
  static getDerivedStateFromError(error) { return { error } }
  componentDidUpdate(prev) { if (this.state.error && prev.resetKey !== this.props.resetKey) this.setState({ error: null }) }
  componentDidCatch(error) { console.error('[ErrorBoundary]', error) }
  render() {
    if (!this.state.error) return this.props.children
    return <EmptyState tone="error" compact={this.props.compact} title="This part could not load" action={{ label: 'Try again', onClick: () => this.setState({ error: null }) }} />
  }
}
