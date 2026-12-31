import { useEffect, useRef, useState, type ReactNode } from 'react'
import {
  BookOpenCheck,
  ChevronLeft,
  ChevronRight,
  Copy,
  Check,
  LoaderCircle,
  Moon,
  Sun,
  X,
  FileText,
} from 'lucide-react'
import { useMutation } from '@tanstack/react-query'
import { ApiError, cache, useData } from './api'

export const roles: Record<string, string> = {
  owner: 'Владелец',
  admin: 'Администратор',
  editor: 'Редактор',
  viewer: 'Читатель',
}
export const date = (s: string) =>
  new Date(s).toLocaleString('ru-RU', { dateStyle: 'medium', timeStyle: 'short' })
export function Brand() {
  return (
    <strong className="brand">
      <BookOpenCheck size={30} strokeWidth={2.2} />
      DocWatcher
    </strong>
  )
}
export function Theme() {
  const [dark, setDark] = useState(document.documentElement.dataset.theme === 'dark')
  return (
    <button
      className="icon"
      title={dark ? 'Светлая тема' : 'Тёмная тема'}
      onClick={() => {
        const value = dark ? 'light' : 'dark'
        localStorage.setItem('theme', value)
        document.documentElement.dataset.theme = value
        setDark(!dark)
      }}
    >
      {dark ? <Sun /> : <Moon />}
    </button>
  )
}
export function Feedback({
  error,
  busy,
  children,
}: {
  error?: unknown
  busy?: boolean
  children?: ReactNode
}) {
  if (error)
    return (
      <p role="alert">
        {error instanceof ApiError ? error.message : 'Ошибка соединения. Повторите попытку.'}{' '}
        {error instanceof ApiError && error.requestId && (
          <small>ID запроса {error.requestId}</small>
        )}
      </p>
    )
  return busy ? (
    <p className="row muted" role="status">
      <LoaderCircle className="spin" />
      {children ?? 'Загрузка…'}
    </p>
  ) : null
}
export function CopyText({ value }: { value: string }) {
  const copy = useMutation({ mutationFn: () => navigator.clipboard.writeText(value) })
  return (
    <button type="button" className="icon" title="Скопировать" onClick={() => copy.mutate()}>
      {copy.isSuccess ? <Check /> : copy.isError ? 'Ошибка' : <Copy />}
    </button>
  )
}
export function Modal({
  title,
  close,
  children,
  wide = false,
}: {
  title: string
  close: () => void
  children: ReactNode
  wide?: boolean
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const el = ref.current!
    el.showModal()
    return () => el.close()
  }, [])
  return (
    <dialog ref={ref} aria-label={title} className={wide ? 'wide' : ''} onCancel={close}>
      <div className="bar">
        <h2>{title}</h2>
        <button className="icon" title="Закрыть" onClick={close}>
          <X />
        </button>
      </div>
      {children}
    </dialog>
  )
}
export function FileName({ name }: { name: string }) {
  return (
    <span className="file">
      <FileText />
      <b>{name}</b>
    </span>
  )
}
export function useList<T>(path: string) {
  const [page, setPage] = useState(0)
  const query = useData<T[]>(
    path + (path.includes('?') ? '&' : '?') + 'limit=20&offset=' + page * 20,
  )
  const rows = query.error ? [] : (query.data ?? [])
  const controls = (
    <>
      <Feedback busy={query.isPending} error={query.error} />
      {!rows.length && query.isSuccess && <p className="muted">Записей пока нет</p>}
      {(page > 0 || rows.length === 20) && (
        <nav className="row">
          <button title="Назад" disabled={!page} onClick={() => setPage(page - 1)}>
            <ChevronLeft />
          </button>
          {page + 1}
          <button title="Далее" disabled={rows.length < 20} onClick={() => setPage(page + 1)}>
            <ChevronRight />
          </button>
        </nav>
      )}
    </>
  )
  return { rows, controls }
}
export function useAction() {
  return useMutation({
    mutationFn: (act: () => Promise<unknown>) => act(),
    onSuccess: () => cache.invalidateQueries({ predicate: (q) => q.queryKey[0] !== 'original' }),
  })
}
