import { beforeEach, afterEach, expect, it, vi } from 'vitest'

beforeEach(() => {
  vi.stubGlobal('sessionStorage', { getItem: () => null, setItem: vi.fn(), removeItem: vi.fn() })
})
afterEach(() => {
  vi.unstubAllGlobals()
})
it('shares a refresh request across concurrent 401 responses', async () => {
  const { api, useSession } = await import('./api')
  useSession.setState({ access: 'old', refresh: 'first' })
  let refreshes = 0
  vi.stubGlobal('fetch', async (path: string, options: RequestInit) => {
    if (path.endsWith('/refresh')) {
      refreshes++
      expect(JSON.parse(String(options.body))).toEqual({ refresh_token: 'first' })
      return Response.json({ access_token: 'new', refresh_token: 'second' })
    }
    if (new Headers(options.headers).get('Authorization') === 'Bearer old')
      return new Response(null, { status: 401 })
    return Response.json('ok')
  })
  expect(await Promise.all([api('/a'), api('/b')])).toEqual(['ok', 'ok'])
  expect(refreshes).toBe(1)
  expect(useSession.getState().refresh).toBe('second')
})
it('drops the session when rotation is rejected', async () => {
  const { api, useSession } = await import('./api')
  useSession.setState({ access: 'old', refresh: 'expired' })
  vi.stubGlobal('fetch', async () => new Response(null, { status: 401 }))
  await expect(api('/documents')).rejects.toMatchObject({ status: 401 })
  expect(useSession.getState().refresh).toBeNull()
})
it('does not replay a pending operation under another account', async () => {
  const { api, useSession, signOut } = await import('./api')
  useSession.setState({ access: 'old', refresh: 'first' })
  const fetch = vi.fn(async () => new Response(null, { status: 401 }))
  vi.stubGlobal('fetch', fetch)
  const pending = api('/documents/1', 'DELETE')
  signOut()
  useSession.setState({ access: 'other', refresh: 'second' })
  await expect(pending).rejects.toMatchObject({ status: 401 })
  expect(fetch).toHaveBeenCalledTimes(1)
})
it('requests comparison only for a pair of versions in agentic mode', async () => {
  const { question } = await import('./Chat')
  expect(question('  test  ', 'semantic')).toMatchObject({
    question: 'test',
    agentic: false,
    rerank: false,
  })
  expect(question('test', 'agentic', 'doc', [1, 3])).toMatchObject({
    mode: 'hybrid',
    document_id: 'doc',
    compare_versions: [1, 3],
    agentic: true,
    rerank: true,
  })
})

it('handles UTF-8 fragments and progress in the same stream', async () => {
  const { question } = await import('./Chat')
  const { chatStream, useSession } = await import('./api')
  useSession.setState({ access: 'jwt' })
  const response = { answer: 'Да.', sources: [] }
  const bytes = new TextEncoder().encode(
    '{"type":"progress","stage":"generation","count":0}\n' +
      JSON.stringify({ type: 'answer', turn_id: 't', response }) +
      '\n',
  )
  vi.stubGlobal('fetch', async (_: string, options: RequestInit) => {
    expect(new Headers(options.headers).get('accept')).toBe('application/x-ndjson')
    return new Response(
      new ReadableStream({
        start(controller) {
          for (const b of bytes) controller.enqueue(new Uint8Array([b]))
          controller.close()
        },
      }),
    )
  })
  const progress = vi.fn()
  const result = await chatStream(
    question('Да?', 'semantic'),
    new AbortController().signal,
    progress,
  )
  expect(progress).toHaveBeenCalledWith('generation', 0)
  expect(result).toEqual({ id: 't', response })
})
it.each([
  ['{"type":"progress","stage":"memory"}\n', 502],
  ['{"type":"error","status":409,"request_id":"r"}\n', 409],
] as const)('rejects interrupted or failed streams %s', async (body, status) => {
  const { question } = await import('./Chat')
  const { chatStream, useSession } = await import('./api')
  useSession.setState({ access: 'jwt' })
  vi.stubGlobal('fetch', async () => new Response(body))
  await expect(
    chatStream(question('Когда?', 'semantic'), new AbortController().signal, vi.fn()),
  ).rejects.toMatchObject({ status })
})
