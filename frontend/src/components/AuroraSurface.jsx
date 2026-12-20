import { MeshGradient } from '@paper-design/shaders-react'
import { useMeasure, useStill } from '../hooks/ui.jsx'
import './AuroraSurface.css'

/* Deep, saturated stops: vivid enough to read as light, dark enough that white text keeps >= 4.5:1
   on the brightest stop with no scrim at all (see DESIGN.md "Contrast"). */
const LIVE = ['#07060e', '#3346ff', '#b026d9', '#0a7356', '#b45a00', '#1d1170']
const PAUSED = ['#07060e', '#262a44', '#33283f', '#1a2a26', '#3a3024', '#100e1c']
/* One strategy's colour only (strategy pages). Same rule: white stays >= 4.5:1 on the brightest stop. */
const TINT = {
  crypto: { live: ['#07060e', '#a8430a', '#3b0f24', '#b45a00', '#5a1d0a', '#140b22'], motion: { distortion: 0.8, swirl: 0.6, speed: 0.28, scale: 1.2, rotation: 18, offsetX: 0.12 } },
  hold: { live: ['#07060e', '#2a3fd0', '#0f1a5c', '#3346ff', '#10205e', '#0a0f2a'], motion: { distortion: 0.8, swirl: 0.55, speed: 0.28, scale: 1.2, rotation: -12, offsetX: 0.08 } },
  hunt: { live: ['#07060e', '#a21fd0', '#3a0c52', '#b026d9', '#4a0f66', '#140b22'], motion: { distortion: 0.8, swirl: 0.6, speed: 0.28, scale: 1.2, rotation: 12, offsetX: 0.1 } },
}

/**
 * AuroraSurface: the moving WebGL light. Place it as the first child of a Tile that has `flush`
 * (or inside a relatively positioned, overflow-hidden box). Hero surfaces ONLY.
 * Props: paused (drains colour and stops), scrim ('left' | 'none') keeps text areas dark,
 * strategy ('hold' | 'hunt' | 'crypto'): light in that strategy's one colour instead of the multicolour Overview set.
 * The canvas is capped at 2x device pixels and 2.2 megapixels, and the library pauses it when the
 * tab is hidden or the surface is off screen.
 */
export function AuroraSurface({ paused = false, scrim = 'left', strategy, className = '' }) {
  const tint = strategy ? TINT[strategy] : null
  const m = tint?.motion ?? { distortion: 0.85, swirl: 0.55, speed: 0.32, scale: 1.15, rotation: -12, offsetX: 0.08 }
  const still = useStill()
  const [ref, box] = useMeasure()
  const dpr = Math.min(2, typeof window !== 'undefined' ? window.devicePixelRatio || 1 : 1)
  const maxPixelCount = Math.min(2_200_000, Math.max(1, box.width * box.height * dpr * dpr))
  return (
    <div ref={ref} aria-hidden="true" className={`aurora ${tint ? `aurora--${strategy}` : ''} ${className}`}>
      <div className="aurora-layer" style={{ filter: paused ? 'saturate(0.35) brightness(0.75)' : 'none' }}>
        <div className="aurora-fallback" />
        {box.width > 0 && (
          <MeshGradient
            className="aurora-canvas"
            style={{ width: '100%', height: '100%' }}
            colors={paused ? PAUSED : tint?.live ?? LIVE}
            distortion={m.distortion} swirl={m.swirl} grainMixer={0.12} grainOverlay={0.06}
            speed={still ? 0 : paused ? 0 : m.speed}
            scale={m.scale} rotation={m.rotation} offsetX={m.offsetX}
            maxPixelCount={maxPixelCount}
          />
        )}
      </div>
      {scrim === 'left' && <div className="aurora-scrim" />}
    </div>
  )
}
