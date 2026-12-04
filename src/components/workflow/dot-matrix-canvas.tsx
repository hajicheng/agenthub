'use client'

import { useViewport } from '@xyflow/react'
import { useEffect, useRef } from 'react'

const MIN_DOT_GAP = 7
const TILE_CELLS = 16
const SOURCE_CELL_SIZE = 64
const MAX_DPR = 2

const CONFIG = {
  dotRadius: 1.05,
  hoverRadius: 96,
  minHoverRadius: 40,
  maxHoverRadius: 142,
} as const

interface PatternCache {
  key: string
  pattern: CanvasPattern
  patternScale: number
  tileScreenSize: number
}

function clamp(value: number, min: number, max: number) {
  return Math.min(max, Math.max(min, value))
}

function positiveModulo(value: number, divisor: number) {
  return ((value % divisor) + divisor) % divisor
}

function dotTone(gridX: number, gridY: number) {
  const raw = Math.sin(gridX * 127.1 + gridY * 311.7) * 43758.5453
  return raw - Math.floor(raw)
}

function createDotPattern(
  ctx: CanvasRenderingContext2D,
  gap: number,
  radius: number,
  dpr: number,
): PatternCache | null {
  const gapPx = gap * dpr
  const patternScale = gapPx / SOURCE_CELL_SIZE
  const tileSourceSize = TILE_CELLS * SOURCE_CELL_SIZE
  const tileScreenSize = gapPx * TILE_CELLS
  const radiusPx = radius * dpr

  const tile = document.createElement('canvas')
  tile.width = tileSourceSize
  tile.height = tileSourceSize
  const tctx = tile.getContext('2d')
  if (!tctx) return null

  tctx.clearRect(0, 0, tileSourceSize, tileSourceSize)
  for (let x = 0; x <= TILE_CELLS; x += 1) {
    for (let y = 0; y <= TILE_CELLS; y += 1) {
      const tone = dotTone(positiveModulo(x, TILE_CELLS), positiveModulo(y, TILE_CELLS))
      const speck = tone > 0.9 ? (tone - 0.9) / 0.1 : 0
      const idleLift = tone * 0.045 + speck * 0.07
      const alpha = clamp(0.31 + idleLift, 0.31, 0.44)
      const base = Math.round(clamp(124 + tone * 16 + speck * 14, 0, 255))
      const dotRadius = (radiusPx + speck * 0.08 * dpr) / patternScale

      tctx.beginPath()
      tctx.fillStyle = `rgba(${base}, ${base}, ${base}, ${alpha})`
      tctx.arc(x * SOURCE_CELL_SIZE, y * SOURCE_CELL_SIZE, dotRadius, 0, Math.PI * 2)
      tctx.fill()
    }
  }

  const pattern = ctx.createPattern(tile, 'repeat')
  if (!pattern || typeof pattern.setTransform !== 'function') return null
  return {
    key: `${gap.toFixed(3)}:${radius.toFixed(3)}:${dpr.toFixed(2)}`,
    pattern,
    patternScale,
    tileScreenSize,
  }
}

export function DotMatrixCanvas({ gridStep = 26 }: { gridStep?: number }) {
  const viewport = useViewport()
  const containerRef = useRef<HTMLDivElement>(null)
  const staticCanvasRef = useRef<HTMLCanvasElement>(null)
  const hoverCanvasRef = useRef<HTMLCanvasElement>(null)

  const viewportRef = useRef(viewport)

  const pointerRef = useRef<{ x: number; y: number; inside: boolean }>({
    x: -9999,
    y: -9999,
    inside: false,
  })
  const patternCacheRef = useRef<PatternCache | null>(null)
  const drawStaticRef = useRef<() => void>(() => {})
  const drawHoverRef = useRef<() => void>(() => {})

  useEffect(() => {
    const container = containerRef.current
    const staticCanvas = staticCanvasRef.current
    const hoverCanvas = hoverCanvasRef.current
    if (!container || !staticCanvas || !hoverCanvas) return

    const staticCtx = staticCanvas.getContext('2d', { alpha: false })
    const hoverCtx = hoverCanvas.getContext('2d')
    if (!staticCtx || !hoverCtx) return

    let bounds = container.getBoundingClientRect()
    let staticRaf: number | null = null
    let hoverRaf: number | null = null

    const syncSize = () => {
      bounds = container.getBoundingClientRect()
      const dpr = Math.min(window.devicePixelRatio || 1, MAX_DPR)
      const targetW = Math.max(1, Math.floor(bounds.width * dpr))
      const targetH = Math.max(1, Math.floor(bounds.height * dpr))

      for (const canvas of [staticCanvas, hoverCanvas]) {
        if (canvas.width !== targetW || canvas.height !== targetH) {
          canvas.width = targetW
          canvas.height = targetH
        }
        canvas.style.width = `${bounds.width}px`
        canvas.style.height = `${bounds.height}px`
      }
    }

    const drawStatic = () => {
      staticRaf = null
      const dpr = Math.min(window.devicePixelRatio || 1, MAX_DPR)
      const { x: vx, y: vy, zoom } = viewportRef.current
      const gap = Math.max(gridStep * zoom, MIN_DOT_GAP)
      const radius = CONFIG.dotRadius * clamp(Math.sqrt(zoom), 0.72, 1.35)

      staticCtx.fillStyle = '#000000'
      staticCtx.fillRect(0, 0, staticCanvas.width, staticCanvas.height)

      const key = `${gap.toFixed(3)}:${radius.toFixed(3)}:${dpr.toFixed(2)}`
      if (!patternCacheRef.current || patternCacheRef.current.key !== key) {
        patternCacheRef.current = createDotPattern(staticCtx, gap, radius, dpr)
      }

      const cache = patternCacheRef.current
      if (!cache) return

      const offsetX = positiveModulo(vx * dpr, cache.tileScreenSize)
      const offsetY = positiveModulo(vy * dpr, cache.tileScreenSize)
      const matrix = new DOMMatrix()
        .translate(offsetX, offsetY)
        .scale(cache.patternScale, cache.patternScale)
      cache.pattern.setTransform(matrix)

      staticCtx.fillStyle = cache.pattern
      staticCtx.fillRect(0, 0, staticCanvas.width, staticCanvas.height)
    }

    const drawHover = () => {
      hoverRaf = null
      hoverCtx.clearRect(0, 0, hoverCanvas.width, hoverCanvas.height)
      if (!pointerRef.current.inside) return

      const dpr = Math.min(window.devicePixelRatio || 1, MAX_DPR)
      const { x: vx, y: vy, zoom } = viewportRef.current
      const gap = Math.max(gridStep * zoom, MIN_DOT_GAP)
      const radius = CONFIG.dotRadius * clamp(Math.sqrt(zoom), 0.72, 1.35)
      const hoverRadius = clamp(
        CONFIG.hoverRadius * Math.sqrt(zoom),
        CONFIG.minHoverRadius,
        CONFIG.maxHoverRadius,
      )

      const pointerX = (pointerRef.current.x - bounds.left) * dpr
      const pointerY = (pointerRef.current.y - bounds.top) * dpr
      const gapPx = gap * dpr
      const radiusPx = radius * dpr
      const hoverRadiusPx = hoverRadius * dpr
      const hoverRadiusSq = hoverRadiusPx * hoverRadiusPx
      const offsetX = vx * dpr
      const offsetY = vy * dpr

      const startX = offsetX + Math.floor((pointerX - hoverRadiusPx - offsetX) / gapPx) * gapPx
      const startY = offsetY + Math.floor((pointerY - hoverRadiusPx - offsetY) / gapPx) * gapPx
      const endX = Math.min(hoverCanvas.width + gapPx, pointerX + hoverRadiusPx + gapPx)
      const endY = Math.min(hoverCanvas.height + gapPx, pointerY + hoverRadiusPx + gapPx)

      for (let x = startX; x <= endX; x += gapPx) {
        for (let y = startY; y <= endY; y += gapPx) {
          const dx = x - pointerX
          const dy = y - pointerY
          const distSq = dx * dx + dy * dy
          if (distSq >= hoverRadiusSq) continue

          const gridX = Math.round((x - offsetX) / gapPx)
          const gridY = Math.round((y - offsetY) / gapPx)
          const tone = dotTone(positiveModulo(gridX, TILE_CELLS), positiveModulo(gridY, TILE_CELLS))
          const speck = tone > 0.9 ? (tone - 0.9) / 0.1 : 0
          const hover = clamp(1 - Math.sqrt(distSq) / hoverRadiusPx, 0, 1)
          const hoverPulse = hover * 0.12
          const staticLift = tone * 0.11 + speck * 0.18
          const alpha = clamp(0.18 + staticLift + hover * 0.72 + hoverPulse, 0.14, 0.96)
          const pink = hover * hover
          const base = 92 + tone * 38 + speck * 48
          const red = Math.round(clamp(base + pink * 137 + hoverPulse * 44, 0, 255))
          const green = Math.round(clamp(base - pink * 14 + hoverPulse * 16, 0, 255))
          const blue = Math.round(clamp(base + pink * 119 + hoverPulse * 36, 0, 255))
          const extraR = (speck * 0.36 + hover * 1.22 + hoverPulse * 0.42) * dpr

          hoverCtx.beginPath()
          hoverCtx.fillStyle = `rgba(${red}, ${green}, ${blue}, ${alpha})`
          hoverCtx.arc(x, y, radiusPx + extraR, 0, Math.PI * 2)
          hoverCtx.fill()
        }
      }
    }

    const scheduleStatic = () => {
      if (staticRaf !== null) return
      staticRaf = window.requestAnimationFrame(drawStatic)
    }

    const scheduleHover = () => {
      if (hoverRaf !== null) return
      hoverRaf = window.requestAnimationFrame(drawHover)
    }

    drawStaticRef.current = scheduleStatic
    drawHoverRef.current = scheduleHover

    syncSize()
    scheduleStatic()

    const ro = new ResizeObserver(() => {
      syncSize()
      scheduleStatic()
      scheduleHover()
    })
    ro.observe(container)

    const host = container.parentElement
    const handlePointerMove = (e: PointerEvent) => {
      pointerRef.current = { x: e.clientX, y: e.clientY, inside: true }
      scheduleHover()
    }
    const handlePointerLeave = () => {
      pointerRef.current.inside = false
      scheduleHover()
    }

    host?.addEventListener('pointermove', handlePointerMove, { passive: true })
    host?.addEventListener('pointerleave', handlePointerLeave)

    return () => {
      ro.disconnect()
      host?.removeEventListener('pointermove', handlePointerMove)
      host?.removeEventListener('pointerleave', handlePointerLeave)
      if (staticRaf !== null) window.cancelAnimationFrame(staticRaf)
      if (hoverRaf !== null) window.cancelAnimationFrame(hoverRaf)
    }
  }, [gridStep])

  useEffect(() => {
    viewportRef.current = viewport
    drawStaticRef.current()
    drawHoverRef.current()
  }, [viewport])

  return (
    <div ref={containerRef} className="pointer-events-none absolute inset-0 -z-10 overflow-hidden bg-black">
      <canvas ref={staticCanvasRef} className="absolute inset-0 block" />
      <canvas ref={hoverCanvasRef} className="absolute inset-0 block" />
    </div>
  )
}
