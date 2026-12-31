import { create } from 'zustand'
import { QueryClient, useQuery } from '@tanstack/react-query'
import type { components } from './api.generated'

export type Schema = components['schemas']
export const cache = new QueryClient({
  defaultOptions: {
    queries: { retry: false, staleTime: 15000, gcTime: 60000 },
    mutations: { retry: false },
  },
})
const key = 'docwatcher.refresh'
let generation = 0
type Session = { refresh: string | null; access?: string }
export const useSession = create<Session>(() => ({ refresh: sessionStorage.getItem(key) }))
export function signOut() {
  generation++
  sessionStorage.removeItem(key)
  useSession.setState({ refresh: null }, true)
  cache.clear()
}
function save(pair: Schema['TokenPair']) {
  sessionStorage.setItem(key, pair.refresh_token)
  useSession.setState({ refresh: pair.refresh_token, access: pair.access_token })
}
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly requestId?: string,
  ) {
    const labels: Record<number, string> = {
      401: 'Проверьте данные для входа или срок действия сессии.',
      403: 'Недостаточно прав для этого действия.',
      404: 'Объект не найден или доступ отозван.',
      409: 'Действие недоступно в текущем состоянии. Обновите данные.',
      413: 'Размер файла превышает 20 МиБ.',
      415: 'Формат файла не поддерживается.',
      422: 'Проверьте формат и значения полей.',
      429: 'Слишком много запросов. Повторите позже.',
      503: 'Сервис временно недоступен. Проверьте конфигурацию сервера.',
    }
    super(labels[status] ?? 'Не удалось выполнить запрос. Попробуйте ещё раз.')
  }
}
async function check(res: Response) {
  if (!res.ok) {
    const body = await res.json().catch(() => null)
    throw new ApiError(res.status, body?.request_id)
  }
  return res
}
async function exchange(path: string, body: unknown) {
  const res = await check(
    await fetch('/api/v1/auth/' + path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  )
  return (await res.json()) as Schema['TokenPair']
}
export async function login(path: string, body: unknown) {
  const pair = await exchange(path, body)
  generation++
  cache.clear()
  save(pair)
  return pair
}
// Only one request may rotate a refresh token. Late 401s reuse the new access token.
let renewing: { token: string; pending: Promise<void> } | undefined
async function renew() {
  const token = useSession.getState().refresh
  if (!token) throw new ApiError(401)
  if (renewing?.token === token) return renewing.pending
  const pending = exchange('refresh', { refresh_token: token })
    .then((pair) => {
      if (useSession.getState().refresh !== token) throw new ApiError(401)
      save(pair)
    })
    .catch((error) => {
      if (
        error instanceof ApiError &&
        error.status === 401 &&
        useSession.getState().refresh === token
      )
        signOut()
      throw error
    })
    .finally(() => {
      if (renewing?.token === token) renewing = undefined
    })
  renewing = { token, pending }
  return pending
}
async function request(path: string, method: string, body?: unknown, signal?: AbortSignal) {
  const started = generation
  if (!useSession.getState().access) await renew()
  if (started !== generation) throw new ApiError(401)
  const session = useSession.getState()
  const send = (access?: string) =>
    fetch('/api/v1' + path, {
      method,
      signal,
      redirect: 'error',
      headers: {
        Authorization: 'Bearer ' + access,
        ...(body && !(body instanceof FormData) ? { 'Content-Type': 'application/json' } : {}),
      },
      body: body instanceof FormData ? body : JSON.stringify(body),
    })
  let res = await send(session.access)
  if (res.status === 401) {
    if (useSession.getState() === session) await renew()
    const current = useSession.getState()
    if (started !== generation || !current.access || signal?.aborted) throw new ApiError(401)
    res = await send(current.access)
    if (res.status === 401 && current === useSession.getState()) signOut()
  }
  if (started !== generation) throw new ApiError(401)
  return check(res)
}
export async function api<T = void>(
  path: string,
  method = 'GET',
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const res = await request(path, method, body, signal)
  return res.status === 204 ? (undefined as T) : res.json()
}
export function useData<T>(path: string, enabled = true) {
  return useQuery({
    queryKey: [path],
    queryFn: ({ signal }) => api<T>(path, 'GET', undefined, signal),
    enabled,
  })
}
export type Original = Pick<Schema['Version'], 'document_id' | 'version' | 'filename'>
export async function original(v: Original, signal?: AbortSignal) {
  return (
    await request(
      '/documents/' + encodeURIComponent(v.document_id) + '/versions/' + v.version + '/download',
      'GET',
      undefined,
      signal,
    )
  ).blob()
}
export async function download(v: Original) {
  const url = URL.createObjectURL(await original(v))
  const a = document.createElement('a')
  a.href = url
  a.download = v.filename
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 30000)
}
