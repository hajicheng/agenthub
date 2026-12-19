import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { createInitialHydrator } from './startup-hydration'

describe('createInitialHydrator', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('loads once on success and ignores subsequent triggers', async () => {
    const load = vi.fn().mockResolvedValue(undefined)
    const hydrator = createInitialHydrator({ load })

    hydrator.trigger()
    await vi.runAllTimersAsync()

    expect(load).toHaveBeenCalledTimes(1)
    expect(hydrator.isLoaded()).toBe(true)

    hydrator.trigger()
    await vi.runAllTimersAsync()
    expect(load).toHaveBeenCalledTimes(1)
  })

  it('retries with exponential backoff until backend becomes ready', async () => {
    const onError = vi.fn()
    const load = vi
      .fn<() => Promise<void>>()
      .mockRejectedValueOnce(new Error('ECONNREFUSED'))
      .mockRejectedValueOnce(new Error('HTTP 500'))
      .mockResolvedValueOnce(undefined)

    const hydrator = createInitialHydrator({
      load,
      initialDelayMs: 500,
      maxDelayMs: 5000,
      onError,
    })

    hydrator.trigger()
    await Promise.resolve()
    await Promise.resolve()
    expect(load).toHaveBeenCalledTimes(1)
    expect(onError).toHaveBeenCalledTimes(1)
    expect(hydrator.isLoaded()).toBe(false)

    await vi.advanceTimersByTimeAsync(499)
    expect(load).toHaveBeenCalledTimes(1)

    await vi.advanceTimersByTimeAsync(1)
    expect(load).toHaveBeenCalledTimes(2)
    expect(onError).toHaveBeenCalledTimes(2)

    await vi.advanceTimersByTimeAsync(999)
    expect(load).toHaveBeenCalledTimes(2)

    await vi.advanceTimersByTimeAsync(1)
    expect(load).toHaveBeenCalledTimes(3)
    expect(hydrator.isLoaded()).toBe(true)
  })

  it('cancels pending backoff and runs immediately when triggered externally', async () => {
    const load = vi
      .fn<() => Promise<void>>()
      .mockRejectedValueOnce(new Error('backend booting'))
      .mockResolvedValueOnce(undefined)

    const hydrator = createInitialHydrator({
      load,
      initialDelayMs: 2000,
    })

    hydrator.trigger()
    await Promise.resolve()
    await Promise.resolve()
    expect(load).toHaveBeenCalledTimes(1)

    // Simulate streamConnected flipping to true before backoff expires
    hydrator.trigger()
    await Promise.resolve()
    await Promise.resolve()
    expect(load).toHaveBeenCalledTimes(2)
    expect(hydrator.isLoaded()).toBe(true)

    // Advancing timers should not fire another request
    await vi.advanceTimersByTimeAsync(5000)
    expect(load).toHaveBeenCalledTimes(2)
  })

  it('deduplicates triggers while a request is in flight', async () => {
    const deferred: { resolve?: () => void } = {}
    const load = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          deferred.resolve = resolve
        }),
    )

    const hydrator = createInitialHydrator({ load })
    hydrator.trigger()
    hydrator.trigger()
    expect(load).toHaveBeenCalledTimes(1)

    deferred.resolve?.()
    await Promise.resolve()
    await Promise.resolve()
    expect(hydrator.isLoaded()).toBe(true)
  })

  it('stops retrying after dispose', async () => {
    const onError = vi.fn()
    const load = vi.fn().mockRejectedValue(new Error('offline'))
    const hydrator = createInitialHydrator({ load, initialDelayMs: 500, onError })

    hydrator.trigger()
    await Promise.resolve()
    await Promise.resolve()
    expect(load).toHaveBeenCalledTimes(1)

    hydrator.dispose()
    await vi.advanceTimersByTimeAsync(10_000)
    expect(load).toHaveBeenCalledTimes(1)
    expect(hydrator.isLoaded()).toBe(false)
  })
})
