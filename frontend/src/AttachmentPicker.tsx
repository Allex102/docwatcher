import { useRef, useState } from 'react'
import { useMutation, useQueries } from '@tanstack/react-query'
import { UploadCloud, X } from 'lucide-react'
import { api, ApiError, cache, uploadDocument, type Schema } from './api'
import { UploadVisibility } from './Sharing'
import { FileName, Modal, useList } from './ui'

export type Attachment = Pick<Schema['Summary'], 'id' | 'title'>
const maxFiles = 5

export function Attachments({
  files,
  remove,
  disabled,
}: {
  files: Attachment[]
  remove: (id: string) => void
  disabled?: boolean
}) {
  if (!files.length) return null
  return (
    <div className="wrap attachments" aria-label="Прикреплённые документы">
      {files.map((file) => (
        <button
          key={file.id}
          type="button"
          className="attachment"
          title={file.title}
          aria-label={'Открепить ' + file.title}
          disabled={disabled}
          onClick={() => remove(file.id)}
        >
          <span>{file.title}</span>
          <X size={14} />
        </button>
      ))}
    </div>
  )
}

function Options({
  filter,
  selected,
  change,
}: {
  filter: string
  selected: Attachment[]
  change: (files: Attachment[]) => void
}) {
  const { rows, controls } = useList<Schema['Summary']>(
    '/documents' + (filter ? '?title=' + encodeURIComponent(filter) : ''),
  )
  return (
    <div className="attachment-options">
      {rows.map((d) => {
        const checked = selected.some((file) => file.id === d.id)
        const ready = d.latest_version?.status === 'indexed'
        return (
          <label key={d.id} className="row">
            <input
              type="checkbox"
              checked={checked}
              disabled={!checked && (!ready || selected.length >= maxFiles)}
              onChange={() =>
                change(checked ? selected.filter((item) => item.id !== d.id) : [...selected, d])
              }
            />
            <FileName name={d.title} />
            {!ready && <small>Не проиндексирован</small>}
          </label>
        )
      })}
      {controls}
    </div>
  )
}

export function AttachmentPicker({
  files,
  canUpload,
  minimum,
  select,
  close,
}: {
  files: Attachment[]
  canUpload: boolean
  minimum: number
  select: (next: Attachment[]) => void
  close: () => void
}) {
  const [selected, setSelected] = useState(files)
  const [search, setSearch] = useState('')
  const filter = search.trim()
  const input = useRef<HTMLInputElement>(null)
  const [shared, setShared] = useState(false)
  const [uploaded, setUploaded] = useState<string[]>([])
  const [errors, setErrors] = useState<string[]>([])
  const upload = useMutation({
    mutationFn: (batch: File[]) =>
      Promise.allSettled(batch.map((file) => uploadDocument(file, undefined, shared))),
    onSuccess: (results, batch) => {
      setShared(false)
      const added: Attachment[] = []
      const failed: string[] = []
      results.forEach((result, index) => {
        if (result.status === 'fulfilled') {
          added.push({ id: result.value.document_id, title: result.value.filename })
        } else {
          failed.push(
            batch[index].name +
              ' — ' +
              (result.reason instanceof ApiError
                ? result.reason.message
                : 'Не удалось загрузить файл.'),
          )
        }
      })
      setErrors(failed)
      setSelected((prev) => [...prev, ...added])
      setUploaded((prev) => [...prev, ...added.map((d) => d.id)])
    },
    onSettled: () =>
      cache.invalidateQueries({ predicate: (q) => String(q.queryKey[0]).startsWith('/documents') }),
  })
  const pending = selected.filter((d) => uploaded.includes(d.id))
  const statuses = useQueries({
    queries: pending.map((d) => ({
      queryKey: ['/documents/' + d.id],
      queryFn: ({ signal }: { signal: AbortSignal }) =>
        api<Schema['Details']>('/documents/' + d.id, 'GET', undefined, signal),
      refetchInterval: (q: { state: { data?: Schema['Details']; error: unknown } }) =>
        q.state.error || ['indexed', 'failed'].includes(q.state.data?.latest_version?.status ?? '')
          ? (false as const)
          : 2500,
    })),
  })
  const processing = statuses.some((q) => q.error || q.data?.latest_version?.status !== 'indexed')
  return (
    <Modal title="Выберите документы" close={close}>
      <div className="stack">
        <input
          type="search"
          aria-label="Поиск по названию"
          placeholder="Поиск по названию"
          value={search}
          maxLength={255}
          onChange={(e) => setSearch(e.target.value)}
        />
        <Attachments
          files={selected}
          remove={(id) => setSelected(selected.filter((d) => d.id !== id))}
        />
        {canUpload && (
          <>
            <UploadVisibility shared={shared} setShared={setShared} disabled={upload.isPending} />
            <input
              type="file"
              hidden
              ref={input}
              multiple
              accept=".txt,.pdf,.docx"
              onChange={(e) => {
                const batch = Array.from(e.target.files ?? [])
                e.target.value = ''
                if (!batch.length) return
                if (batch.length + selected.length > maxFiles) {
                  setErrors(['Можно прикрепить до пяти файлов. Выберите меньше документов.'])
                  return
                }
                setErrors([])
                upload.mutate(batch)
              }}
            />
            <button
              type="button"
              disabled={upload.isPending || selected.length >= maxFiles}
              onClick={() => input.current?.click()}
            >
              <UploadCloud /> {upload.isPending ? 'Загрузка…' : 'Загрузить с устройства'}
            </button>
            <small>PDF, DOCX и TXT до 20 МиБ каждый. Файлы сохранятся в библиотеке.</small>
            {errors.map((error, i) => (
              <small key={i} role="alert">
                {error}
              </small>
            ))}
            {statuses.map((status, i) => {
              const state = status.data?.latest_version?.status
              if (state === 'indexed' && !status.error) return null
              return (
                <small role="status" key={pending[i].id}>
                  {pending[i].title} —{' '}
                  {status.error || state === 'failed'
                    ? 'Ошибка обработки. Открепите файл.'
                    : 'Идёт индексация…'}
                </small>
              )
            })}
          </>
        )}
        <fieldset className="attachment-list" disabled={upload.isPending}>
          <Options key={filter} filter={filter} selected={selected} change={setSelected} />
        </fieldset>
        <div className="bar">
          <small>
            {minimum === 2 ? 'Для сравнения нужно минимум два файла. ' : ''}Выбрано{' '}
            {selected.length} из {maxFiles}
          </small>
          <button
            type="button"
            className="primary"
            disabled={selected.length < minimum || upload.isPending || processing}
            onClick={() => select(selected)}
          >
            Готово
          </button>
        </div>
      </div>
    </Modal>
  )
}
