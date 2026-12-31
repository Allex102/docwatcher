import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { useMutation, useQuery } from '@tanstack/react-query'
import {
  ArrowLeft,
  FolderInput,
  FolderPlus,
  Star,
  Plus,
  Trash2,
  Users,
  UploadCloud,
} from 'lucide-react'
import { api, ApiError, cache, useData, type Schema } from './api'
import { Chat } from './Chat'
import { Reader } from './Reader'
import { CopyText, date, Feedback, FileName, Modal, useAction, useList } from './ui'

type Version = Schema['Version']
export type WithUser = { me: Schema['Profile'] }
const labels: Record<Version['status'], string> = {
  uploaded: 'Загружен',
  pending: 'В очереди',
  processing: 'Обработка',
  chunking: 'Разбиение',
  chunked: 'Разбит на фрагменты',
  embedding: 'Индексация',
  indexed: 'Готов',
  failed: 'Ошибка',
}
function Status({ v }: { v: Version }) {
  return (
    <span className={'status ' + v.status}>
      {labels[v.status]} {v.error_code}
    </span>
  )
}
const size = (n: number) =>
  n < 1048576 ? Math.ceil(n / 1024) + ' КиБ' : (n / 1048576).toFixed(1) + ' МиБ'
function usePolling(active: boolean) {
  useEffect(() => {
    if (!active) return
    const interval = setInterval(() => {
      if (!document.hidden)
        void cache.invalidateQueries(
          { predicate: (q) => String(q.queryKey[0]).startsWith('/documents') },
          { cancelRefetch: false },
        )
    }, 5000)
    return () => clearInterval(interval)
  }, [active])
}
const processing = (v?: Version | null) => !!v && !['failed', 'indexed'].includes(v.status)
function Upload({ id }: { id?: string }) {
  const ref = useRef<HTMLInputElement>(null)
  const navigate = useNavigate()
  const [tooBig, setTooBig] = useState(false)
  const upload = useMutation({
    mutationFn: (file: File) => {
      const data = new FormData()
      data.set('file', file)
      return api<Version>(id ? '/documents/' + id + '/versions' : '/documents', 'POST', data)
    },
    onSuccess: (v) => {
      void cache.invalidateQueries({
        predicate: (q) => String(q.queryKey[0]).startsWith('/documents'),
      })
      navigate('/documents/' + v.document_id)
    },
  })
  return (
    <div>
      <input
        hidden
        type="file"
        accept=".pdf,.txt,.docx"
        ref={ref}
        onChange={(e) => {
          const file = e.target.files?.[0]
          e.target.value = ''
          if (!file) return
          setTooBig(file.size > 20 * 1024 * 1024)
          if (file.size <= 20 * 1024 * 1024) upload.mutate(file)
        }}
      />
      <button className="primary" disabled={upload.isPending} onClick={() => ref.current?.click()}>
        <UploadCloud />
        {id ? 'Новая версия' : 'Загрузить'}
      </button>
      {tooBig ? (
        <p role="alert">Максимальный размер — 20 МиБ</p>
      ) : (
        <Feedback busy={upload.isPending} error={upload.error} />
      )}
    </div>
  )
}
type Folder = Schema['Folder']

function LibraryRows({ path, folders }: { path: string; folders: Folder[] }) {
  const { rows, controls } = useList<Schema['Summary']>(path)
  const change = useAction()
  const [moving, setMoving] = useState<Schema['Summary']>()
  function organize(id: string, data: Schema['PreferenceChange']) {
    change.mutate(() => api('/documents/' + id + '/preferences', 'PATCH', data), {
      onSuccess: () => setMoving(undefined),
    })
  }
  usePolling(rows.some((d) => processing(d.latest_version)))
  return (
    <>
      {!moving && <Feedback error={change.error} />}
      <div className="docrow captions">
        <span>Название</span>
        <span>Размер</span>
        <span>Изменён</span>
        <span>Статус</span>
      </div>
      {rows.map((d) => {
        const v = d.latest_version
        const folder = folders.find((f) => f.id === d.folder_id)
        return (
          <div key={d.id} className="docrow">
            <Link to={'/documents/' + d.id}>
              <FileName name={d.title} />
              {folder && <small className="folder-tag">{folder.name}</small>}
            </Link>
            <small>{v && size(v.size_bytes)}</small>
            <small>{date(v?.created_at ?? d.created_at)}</small>
            <span>{v && <Status v={v} />}</span>
            <div className="row library-actions">
              <button
                className="icon"
                title={d.favorite ? 'Убрать из избранного' : 'В избранное'}
                aria-pressed={d.favorite}
                disabled={change.isPending}
                onClick={() => organize(d.id, { favorite: !d.favorite })}
              >
                <Star fill={d.favorite ? 'currentColor' : 'none'} />
              </button>
              <button
                className="icon"
                title="Переместить в папку"
                disabled={change.isPending}
                onClick={() => {
                  change.reset()
                  setMoving(d)
                }}
              >
                <FolderInput />
              </button>
            </div>
          </div>
        )
      })}
      {controls}
      {moving && (
        <Modal title="Переместить в папку" close={() => setMoving(undefined)}>
          <form
            className="stack"
            onSubmit={(e) => {
              e.preventDefault()
              const value = new FormData(e.currentTarget).get('folder')
              organize(moving.id, { folder_id: value ? String(value) : null })
            }}
          >
            <FileName name={moving.title} />
            {folders.length === 0 && <small>Создайте личную папку в разделе «Документы».</small>}
            <select
              name="folder"
              aria-label="Папка назначения"
              defaultValue={moving.folder_id ?? ''}
            >
              <option value="">Без папки</option>
              {folders.map((f) => (
                <option key={f.id} value={f.id}>
                  {f.name}
                </option>
              ))}
            </select>
            <button className="primary" disabled={change.isPending}>
              Сохранить
            </button>
            <Feedback error={change.error} />
          </form>
        </Modal>
      )}
    </>
  )
}

export function Documents({ me }: WithUser) {
  const folders = useQuery({
    queryKey: ['/documents/folders'],
    queryFn: async ({ signal }) => {
      const items: Folder[] = []
      for (;;) {
        const batch = await api<Folder[]>(
          '/documents/folders?limit=100&offset=' + items.length,
          'GET',
          undefined,
          signal,
        )
        items.push(...batch)
        if (batch.length < 100) return items
      }
    },
  })
  const [folder, setFolder] = useState('')
  const [creating, setCreating] = useState(false)
  const [favorites, setFavorites] = useState(false)
  const [title, setTitle] = useState('')
  const [filter, setFilter] = useState('')
  useEffect(() => {
    const timer = setTimeout(() => setFilter(title.trim()), 250)
    return () => clearTimeout(timer)
  }, [title])
  const action = useAction()
  const params = new URLSearchParams()
  if (folder) params.set('folder_id', folder)
  if (favorites) params.set('favorites', 'true')
  if (filter) params.set('title', filter)
  const path = '/documents' + (params.size ? '?' + params : '')
  return (
    <section className="page">
      <div className="bar">
        <h1>Документы</h1>
        {me.role !== 'viewer' && <Upload />}
      </div>
      <p className="muted">
        {me.role === 'viewer' ? 'Доступные для чтения файлы' : 'PDF, DOCX и TXT до 20 МиБ'}
      </p>
      <div className="wrap library">
        <input
          type="search"
          aria-label="Поиск по названию"
          placeholder="Поиск по названию"
          maxLength={255}
          value={title}
          onChange={(e) => setTitle(e.target.value)}
        />
        <button aria-pressed={favorites} onClick={() => setFavorites(!favorites)}>
          <Star />
          Избранное
        </button>
        <select
          aria-label="Личная папка"
          value={folder}
          onChange={(e) => setFolder(e.target.value)}
        >
          <option value="">Все папки</option>
          {folders.data?.map((f) => (
            <option key={f.id} value={f.id}>
              {f.name}
            </option>
          ))}
        </select>
        <button
          title="Новая папка"
          onClick={() => {
            action.reset()
            setCreating(true)
          }}
        >
          <FolderPlus />
        </button>
        {folder && (
          <button
            className="danger"
            title="Удалить папку"
            disabled={action.isPending}
            onClick={() => {
              if (confirm('Удалить личную папку? Все документы сохранятся.'))
                action.mutate(() => api('/documents/folders/' + folder, 'DELETE'), {
                  onSuccess: () => setFolder(''),
                })
            }}
          >
            <Trash2 />
          </button>
        )}
      </div>
      <Feedback error={folders.error ?? (!creating && action.error)} />
      {creating && (
        <Modal title="Новая папка" close={() => setCreating(false)}>
          <form
            className="stack"
            onSubmit={(e) => {
              e.preventDefault()
              const name = String(new FormData(e.currentTarget).get('name')).trim()
              if (name)
                action.mutate(async () => {
                  const created = await api<Folder>('/documents/folders', 'POST', { name })
                  setFolder(created.id)
                  setCreating(false)
                })
            }}
          >
            <label>
              Название папки
              <input name="name" required maxLength={100} pattern=".*\S.*" />
            </label>
            <small>Папка видна только вам. Доступ к файлам останется прежним.</small>
            <button className="primary" disabled={action.isPending}>
              Создать
            </button>
            {action.error instanceof ApiError && action.error.status === 409 ? (
              <p role="alert">Такое название уже занято</p>
            ) : (
              <Feedback error={action.error} />
            )}
          </form>
        </Modal>
      )}
      <LibraryRows key={path} path={path} folders={folders.data ?? []} />
    </section>
  )
}
function Access({ path }: { path: string }) {
  const { rows, controls } = useList<Schema['GrantInfo']>(path)
  const change = useAction()
  return (
    <div className="stack">
      <p>Чтение и скачивание всех версий, включая будущие.</p>
      <form
        className="stack"
        onSubmit={(e) => {
          e.preventDefault()
          const form = e.currentTarget
          const data = new FormData(form)
          change.mutate(
            () => api(path + '/' + data.get('kind') + '/' + data.get('target'), 'PUT'),
            { onSuccess: () => form.reset() },
          )
        }}
      >
        <select aria-label="Получатель" name="kind">
          <option value="user">Пользователь</option>
          <option value="group">Группа</option>
        </select>
        <input required name="target" pattern="[0-9a-fA-F\-]{36}" placeholder="UUID получателя" />
        <button className="primary" disabled={change.isPending}>
          <Plus />
          Предоставить доступ
        </button>
      </form>
      <Feedback error={change.error} />
      {rows.map((g) => (
        <div key={g.kind + g.recipient_id} className="bar">
          <span>
            {g.kind === 'group' ? 'Группа' : 'Пользователь'} · {g.recipient_id}
          </span>
          <button
            disabled={change.isPending}
            onClick={() => {
              if (confirm('Отозвать доступ?'))
                change.mutate(() => api(path + '/' + g.kind + '/' + g.recipient_id, 'DELETE'))
            }}
          >
            Отозвать
          </button>
        </div>
      ))}
      {controls}
    </div>
  )
}
export function DocumentPage({ me }: WithUser) {
  const { id } = useParams()
  const path = '/documents/' + encodeURIComponent(id!)
  const { data, error, isPending } = useData<Schema['Details']>(path)
  const [number, setNumber] = useState<number>()
  const [old, setOld] = useState<number>()
  const [access, setAccess] = useState(false)
  const action = useAction()
  const navigate = useNavigate()
  const versions = data?.versions ?? []
  usePolling(versions.some(processing))
  const v = versions.find((v) => v.version === number) ?? versions[0]
  if (!data || error)
    return (
      <div className="page">
        <Feedback error={error} busy={isPending} />
      </div>
    )
  const edit = data.owner_id === me.user_id && me.role !== 'viewer'
  const older = versions.filter((item) => item.version < v?.version)
  return (
    <section className="page full">
      <Link to="/documents" className="link">
        <ArrowLeft />
        Документы
      </Link>
      <div className="bar">
        <h2>{data.title}</h2>
        <CopyText value={data.id} />
      </div>
      <div className="wrap">
        {v && (
          <>
            <select
              aria-label="Версия"
              value={v.version}
              onChange={(e) => {
                setNumber(Number(e.target.value))
                setOld(undefined)
              }}
            >
              {versions.map((item) => (
                <option key={item.version} value={item.version}>
                  Версия {item.version} · {date(item.created_at)}
                </option>
              ))}
            </select>
            <Status v={v} />
            <small>
              {size(v.size_bytes)} · Фрагментов {v.chunk_count}
            </small>
            {!!older.length && (
              <select
                aria-label="Сравнить с версией"
                value={old ?? ''}
                onChange={(e) => setOld(Number(e.target.value) || undefined)}
              >
                <option value="">Без сравнения</option>
                {older.map((item) => (
                  <option key={item.version} value={item.version}>
                    Сравнить с v{item.version}
                  </option>
                ))}
              </select>
            )}
          </>
        )}
        {edit && (
          <>
            <Upload id={id} />
            <button onClick={() => setAccess(true)}>
              <Users />
              Доступ
            </button>
            {access && (
              <Modal title="Доступ к документу" close={() => setAccess(false)}>
                <Access path={path + '/acl'} />
              </Modal>
            )}
            {v && v.status === 'failed' && (
              <button
                disabled={action.isPending}
                onClick={() =>
                  action.mutate(() => api(path + '/versions/' + v.version + '/reprocess', 'POST'))
                }
              >
                Повторить обработку
              </button>
            )}
            <button
              disabled={action.isPending}
              onClick={() => action.mutate(() => api(path + '/reindex', 'POST'))}
            >
              Переиндексировать
            </button>
            <button
              className="danger"
              title="Удалить документ"
              disabled={action.isPending}
              onClick={() => {
                if (confirm('Удалить документ и все версии без возможности восстановления?'))
                  action.mutate(() => api(path, 'DELETE'), {
                    onSuccess: () => navigate('/documents'),
                  })
              }}
            >
              <Trash2 />
            </button>
          </>
        )}
      </div>
      <Feedback error={action.error} busy={action.isPending} />
      {v && (
        <div className="split">
          <div>
            <h3>{v.filename}</h3>
            <Reader key={v.version} source={v} />
          </div>
          <div>
            {!old && <small>Поиск для чата выполняется по последней версии документа.</small>}
            <Chat
              key={v.version + '-' + old}
              me={me}
              doc={data}
              compare={old ? [old, v.version] : undefined}
            />
          </div>
        </div>
      )}
    </section>
  )
}
