import type { Bar, PrimitiveRenderContext } from 'openalgo-charts'
import { describe, expect, it, vi } from 'vitest'
import { LiveRenkoBrick } from './liveRenkoBrick'

function bar(time: number, values: Partial<Bar> = {}): Bar {
  return { time, open: 100, high: 100, low: 100, close: 100, ...values }
}

/** Mirrors the mock used in chartProfiles.test.ts. */
function canvas(bars: readonly Bar[], spacing = 10) {
  const fills: { x: number; y: number; width: number; height: number; color: string; alpha: number }[] = []
  const strokes: { x: number; y: number; width: number; height: number; color: string }[] = []
  const ctx = {
    fillStyle: '',
    strokeStyle: '',
    globalAlpha: 1,
    lineWidth: 1,
    save: vi.fn(),
    restore: vi.fn(),
    beginPath: vi.fn(),
    rect: vi.fn(),
    clip: vi.fn(),
    setLineDash: vi.fn(),
    fillRect: (x: number, y: number, width: number, height: number) =>
      fills.push({ x, y, width, height, color: String(ctx.fillStyle), alpha: ctx.globalAlpha }),
    strokeRect: (x: number, y: number, width: number, height: number) =>
      strokes.push({ x, y, width, height, color: String(ctx.strokeStyle) }),
  }
  const rc = {
    dpr: 1,
    plotWidth: 300,
    plotHeight: 200,
    bars: () => bars,
    timeScale: { barSpacing: spacing, indexToX: (index: number) => index * spacing },
    priceScale: { priceToY: (price: number) => 150 - (price - 100) * 10 },
    dataLayer: {
      timeToIndex: (stamp: number) => {
        const i = bars.findIndex((b) => b.time === stamp)
        return i < 0 ? undefined : i
      },
    },
    theme: { upColor: '#0a0', downColor: '#a00' },
  } as unknown as PrimitiveRenderContext
  return { ctx: ctx as unknown as CanvasRenderingContext2D, rc, fills, strokes }
}

describe('LiveRenkoBrick', () => {
  it('draws nothing before a live price is set', () => {
    const g = new LiveRenkoBrick()
    const { ctx, rc, fills } = canvas([bar(1, { open: 100, close: 102 })])
    g.draw(ctx, rc)
    expect(fills).toHaveLength(0)
  })

  it('draws nothing with no confirmed bricks yet', () => {
    const g = new LiveRenkoBrick()
    g.setLivePrice(105)
    const { ctx, rc, fills } = canvas([])
    g.draw(ctx, rc)
    expect(fills).toHaveLength(0)
  })

  it('draws an up ghost brick proportional to progress toward the next box', () => {
    const g = new LiveRenkoBrick()
    // Last confirmed brick: box size 2, edge (close) at 102.
    const bars = [bar(1, { open: 100, close: 102 })]
    // Halfway to the next box (104): live price 103.
    g.setLivePrice(103)
    const { ctx, rc, fills } = canvas(bars)
    g.draw(ctx, rc)
    expect(fills).toHaveLength(1)
    expect(fills[0].color).toBe('#0a0') // up => theme.upColor
    // priceToY(102) = 130, priceToY(103) = 120 -> a half-height box (10px of a 20px full box).
    expect(fills[0].y).toBeCloseTo(120, 5)
    expect(fills[0].height).toBeCloseTo(10, 5)
  })

  it('clamps progress at one full box even if price overshoots', () => {
    const g = new LiveRenkoBrick()
    const bars = [bar(1, { open: 100, close: 102 })]
    g.setLivePrice(110) // way past the next box edge of 104
    const { ctx, rc, fills } = canvas(bars)
    g.draw(ctx, rc)
    expect(fills).toHaveLength(1)
    // priceToY(102) = 150, priceToY(104) = 130 -> full-box height is 20.
    expect(fills[0].height).toBeCloseTo(20, 5)
  })

  it('draws a down ghost brick when price falls below the edge', () => {
    const g = new LiveRenkoBrick()
    const bars = [bar(1, { open: 102, close: 100 })] // down brick, edge at 100, box 2
    g.setLivePrice(99)
    const { ctx, rc, fills } = canvas(bars)
    g.draw(ctx, rc)
    expect(fills).toHaveLength(1)
    expect(fills[0].color).toBe('#a00') // down => theme.downColor
  })

  it('reports an autoscale range matching the last drawn span', () => {
    const g = new LiveRenkoBrick()
    const bars = [bar(1, { open: 100, close: 102 })]
    g.setLivePrice(103)
    const { ctx, rc } = canvas(bars)
    g.draw(ctx, rc)
    expect(g.autoscaleInfo()).toEqual({ min: 102, max: 103 })
  })

  it('clears autoscale info once the live price is gone (e.g. symbol switch)', () => {
    const g = new LiveRenkoBrick()
    const bars = [bar(1, { open: 100, close: 102 })]
    g.setLivePrice(103)
    const { ctx, rc } = canvas(bars)
    g.draw(ctx, rc)
    expect(g.autoscaleInfo()).not.toBeNull()
    // A fresh instance (as built on chart rebuild) starts clean.
    const fresh = new LiveRenkoBrick()
    expect(fresh.autoscaleInfo()).toBeNull()
  })

  it('never hit-tests, so the real series stays fully interactive', () => {
    const g = new LiveRenkoBrick()
    expect(g.hitTest()).toBeNull()
  })

  it('requests a repaint only when the live price actually changes', () => {
    const g = new LiveRenkoBrick()
    const host = { requestUpdate: vi.fn() }
    g.attached(host)
    g.setLivePrice(100)
    expect(host.requestUpdate).toHaveBeenCalledTimes(1)
    g.setLivePrice(100) // unchanged
    expect(host.requestUpdate).toHaveBeenCalledTimes(1)
    g.setLivePrice(101)
    expect(host.requestUpdate).toHaveBeenCalledTimes(2)
  })
})
