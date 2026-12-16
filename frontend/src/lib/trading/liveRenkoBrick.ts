/**
 * Live Renko "forming brick" overlay.
 *
 * openalgo-charts' RenkoTransform only emits a brick once price has moved a
 * full box from the last brick's far edge (see `push()` in
 * openalgo-charts/src/transform/renko.ts: every tick that doesn't complete a
 * box returns an empty array). That's correct for the *real* Renko series,
 * but it means nothing is drawn between threshold crossings -- the chart
 * looks like a snapshot instead of live.
 *
 * This primitive draws a second, separate, semi-transparent "ghost" brick on
 * top of the real series, showing how far the live price has progressed
 * toward the next box, and repaints on every tick. It never touches the
 * Renko transform, the candlestick renderer, or any other chart type --
 * purely an additive overlay using the engine's own public primitive API
 * (`IPrimitive` / `chart.addPrimitive`), the same mechanism this app already
 * uses for the trade buttons, order lines and profile overlays.
 *
 * Box size and the current edge are read straight off the last confirmed
 * brick (`|close - open|` and `close`) rather than re-implementing the
 * transform's fixed/percent/ATR sizing -- every confirmed brick is already
 * exactly one box tall, so this stays correct in whichever sizing mode the
 * user picked, with no duplicated logic to drift out of sync.
 */
import type { IPrimitive, PrimitiveHost, PrimitiveRenderContext, ZOrder } from 'openalgo-charts'

interface Span {
  edge: number
  farEdge: number
  up: boolean
}

export class LiveRenkoBrick implements IPrimitive {
  private _host: PrimitiveHost | null = null
  private _livePrice: number | null = null
  /** Cached from the last draw(), since autoscaleInfo() takes no arguments and can't read rc.bars() itself. One frame stale at worst -- immaterial for autoscale. */
  private _lastSpan: Span | null = null

  public attached(host: PrimitiveHost): void {
    this._host = host
  }

  public detached(): void {
    this._host = null
  }

  /** Called on every tick. No-op (and no repaint) if the price hasn't moved. */
  public setLivePrice(price: number): void {
    if (!(price > 0) || price === this._livePrice) return
    this._livePrice = price
    this._host?.requestUpdate()
  }

  public zOrder(): ZOrder {
    return 'top'
  }

  /** Never hit: the real series and crosshair stay fully interactive underneath. */
  public hitTest(): null {
    return null
  }

  /**
   * Expands autoscale to the ghost's current far edge, so a live price
   * running ahead of the last confirmed brick isn't clipped off the pane
   * before a real brick catches up to it.
   */
  public autoscaleInfo(): { min: number; max: number } | null {
    const span = this._lastSpan
    return span ? { min: Math.min(span.edge, span.farEdge), max: Math.max(span.edge, span.farEdge) } : null
  }

  private _computeSpan(last: { open: number; close: number }, price: number): Span | null {
    const box = Math.abs(last.close - last.open)
    if (!(box > 0)) return null
    const edge = last.close
    const diff = price - edge
    if (diff === 0) return null
    const up = diff > 0
    // Fraction of the next box covered so far, capped at one box: anything
    // past a full box would already be a real, confirmed brick.
    const frac = Math.min(Math.abs(diff) / box, 1)
    const farEdge = up ? edge + frac * box : edge - frac * box
    return { edge, farEdge, up }
  }

  public draw(ctx: CanvasRenderingContext2D, rc: PrimitiveRenderContext): void {
    const price = this._livePrice
    if (price == null) {
      this._lastSpan = null
      return
    }
    const bars = rc.bars?.() ?? []
    const last = bars[bars.length - 1]
    if (!last) {
      this._lastSpan = null
      return
    }
    const span = this._computeSpan(last, price)
    this._lastSpan = span
    if (!span) return

    const lastIndex = rc.dataLayer.timeToIndex(last.time)
    if (lastIndex === undefined) return
    const index = lastIndex + 1 // one slot past the last confirmed brick

    const dpr = rc.dpr
    const w = rc.plotWidth * dpr
    const h = rc.plotHeight * dpr
    if (w <= 0 || h <= 0) return

    const centerX = rc.timeScale.indexToX(index) * dpr
    const barW = rc.timeScale.barSpacing * dpr
    const left = centerX - barW / 2
    if (left + barW < 0 || left > w) return // fully offscreen

    const y0 = rc.priceScale.priceToY(span.edge) * dpr
    const y1 = rc.priceScale.priceToY(span.farEdge) * dpr
    const top = Math.min(y0, y1)
    const height = Math.max(1, Math.abs(y1 - y0))

    const color = span.up ? rc.theme.upColor : rc.theme.downColor

    ctx.save()
    ctx.beginPath()
    ctx.rect(0, 0, w, h)
    ctx.clip()

    ctx.globalAlpha = 0.35
    ctx.fillStyle = color
    ctx.fillRect(left, top, barW, height)

    ctx.globalAlpha = 1
    ctx.setLineDash([4 * dpr, 3 * dpr])
    ctx.strokeStyle = color
    ctx.lineWidth = Math.max(1, Math.round(dpr))
    ctx.strokeRect(left + 0.5, top + 0.5, Math.max(0, barW - 1), Math.max(0, height - 1))

    ctx.restore()
  }
}
