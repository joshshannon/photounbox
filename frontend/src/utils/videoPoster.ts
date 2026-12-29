/**
 * Client-side video poster frame extractor using native browser <video> + <canvas>.
 *
 * Uses a bounded in-memory cache and concurrency queue so scrolling through a
 * library grid never exceeds browser WebMediaPlayer limits or saturates the NAS.
 */

const MAX_CACHE_ENTRIES = 300
const MAX_CONCURRENT_DECODES = 3
const DECODE_TIMEOUT_MS = 10_000
const DEFAULT_MAX_SIZE = 320

const posterCache = new Map<string, string | null>()
const inFlight = new Map<string, Promise<string | null>>()

interface QueueItem {
  url: string
  maxSize: number
  resolve: (dataUrl: string | null) => void
}

const decodeQueue: QueueItem[] = []
let activeDecodes = 0

export function getCachedVideoPoster(url: string | null | undefined): string | null | undefined {
  if (!url) return undefined
  if (!posterCache.has(url)) return undefined
  return posterCache.get(url) ?? null
}

function setCachedPoster(url: string, value: string | null): void {
  if (posterCache.has(url)) {
    posterCache.delete(url)
  } else if (posterCache.size >= MAX_CACHE_ENTRIES) {
    const oldestKey = posterCache.keys().next().value
    if (oldestKey !== undefined) {
      posterCache.delete(oldestKey)
    }
  }
  posterCache.set(url, value)
}

function drainQueue(): void {
  while (activeDecodes < MAX_CONCURRENT_DECODES && decodeQueue.length > 0) {
    const next = decodeQueue.shift()!
    activeDecodes += 1
    extractFrameDataUrl(next.url, next.maxSize)
      .then((result) => {
        setCachedPoster(next.url, result)
        next.resolve(result)
      })
      .catch(() => {
        setCachedPoster(next.url, null)
        next.resolve(null)
      })
      .finally(() => {
        activeDecodes -= 1
        inFlight.delete(next.url)
        drainQueue()
      })
  }
}

export function loadVideoPoster(url: string, maxSize: number = DEFAULT_MAX_SIZE): Promise<string | null> {
  if (posterCache.has(url)) {
    return Promise.resolve(posterCache.get(url) ?? null)
  }
  const existing = inFlight.get(url)
  if (existing) {
    return existing
  }
  const promise = new Promise<string | null>((resolve) => {
    decodeQueue.push({ url, maxSize, resolve })
    drainQueue()
  })
  inFlight.set(url, promise)
  return promise
}

function extractFrameDataUrl(url: string, maxSize: number): Promise<string | null> {
  return new Promise((resolve) => {
    const video = document.createElement('video')
    video.muted = true
    video.playsInline = true
    video.preload = 'auto'

    let settled = false
    let seekAttempted = false

    const cleanup = () => {
      window.clearTimeout(timer)
      video.onloadedmetadata = null
      video.onloadeddata = null
      video.onseeked = null
      video.onerror = null
      try {
        video.pause()
        video.removeAttribute('src')
        video.load()
      } catch {
        // Ignore teardown errors on detached element
      }
    }

    const finish = (result: string | null) => {
      if (settled) return
      settled = true
      cleanup()
      resolve(result)
    }

    const captureCurrentFrame = (): boolean => {
      const vw = video.videoWidth
      const vh = video.videoHeight
      if (!vw || !vh) return false

      const scale = Math.min(1, maxSize / Math.max(vw, vh))
      const width = Math.max(1, Math.round(vw * scale))
      const height = Math.max(1, Math.round(vh * scale))

      const canvas = document.createElement('canvas')
      canvas.width = width
      canvas.height = height
      const ctx = canvas.getContext('2d')
      if (!ctx) return false

      try {
        ctx.drawImage(video, 0, 0, width, height)
        const dataUrl = canvas.toDataURL('image/jpeg', 0.8)
        finish(dataUrl.startsWith('data:image/') ? dataUrl : null)
        return true
      } catch {
        finish(null)
        return true
      }
    }

    const timer = window.setTimeout(() => {
      // Last-chance capture if a frame is already decoded before timeout
      if (!captureCurrentFrame()) {
        finish(null)
      }
    }, DECODE_TIMEOUT_MS)

    video.onloadedmetadata = () => {
      if (settled) return
      const dur = video.duration
      const targetTime =
        Number.isFinite(dur) && dur > 0.2 ? Math.min(0.5, dur / 3) : 0

      if (targetTime > 0) {
        seekAttempted = true
        try {
          video.currentTime = targetTime
          return
        } catch {
          // Fall through to capture first decoded frame
        }
      }
      if (video.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA) {
        captureCurrentFrame()
      }
    }

    video.onseeked = () => {
      if (settled) return
      if (!captureCurrentFrame()) {
        finish(null)
      }
    }

    video.onloadeddata = () => {
      if (settled) return
      if (!seekAttempted) {
        captureCurrentFrame()
      }
    }

    video.onerror = () => {
      finish(null)
    }

    video.src = url
    video.load()
  })
}
