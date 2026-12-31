import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, type Schema } from './api'
import { Feedback, useAction, useList } from './ui'

type Change = Schema['AccessChange']
type Kind = Change['kind']
type Option = Schema['RecipientOption']

export function UploadVisibility({
  shared,
  setShared,
  disabled,
}: {
  shared: boolean
  setShared: (value: boolean) => void
  disabled: boolean
}) {
  return (
    <label className="row">
      <input
        type="checkbox"
        checked={shared}
        disabled={disabled}
        onChange={(e) => setShared(e.target.checked)}
      />
      Открыть всей организации при загрузке
    </label>
  )
}

export function RecipientPicker({
  kind,
  forGroup = false,
  editor = false,
}: {
  kind: 'user' | 'group'
  forGroup?: boolean
  editor?: boolean
}) {
  const [text, setText] = useState('')
  const [query, setQuery] = useState('')
  const exact = editor && kind === 'user'
  useEffect(() => {
    const timer = setTimeout(() => setQuery(text.trim()), 250)
    return () => clearTimeout(timer)
  }, [text])
  const enabled = !exact || query.includes('@')
  const options = useQuery({
    queryKey: ['/documents/access/recipients', kind, query, forGroup],
    queryFn: ({ signal }) =>
      api<Option[]>(
        '/documents/access/recipients',
        'POST',
        { kind, query, for_group: forGroup },
        signal,
      ),
    enabled,
  })
  const ready = enabled && query === text.trim() && options.isSuccess
  return (
    <>
      <input
        type="search"
        aria-label="Поиск получателя"
        maxLength={254}
        placeholder={
          kind === 'group' ? 'Название группы' : exact ? 'Полный email участника' : 'Поиск по email'
        }
        value={text}
        onChange={(e) => setText(e.target.value)}
      />
      <select
        required
        name="target"
        aria-label={kind === 'group' ? 'Группа' : 'Участник'}
        key={text}
        defaultValue=""
      >
        <option value="">
          {ready && !options.data?.length
            ? 'Ничего не найдено'
            : kind === 'group'
              ? 'Выберите группу'
              : 'Выберите участника'}
        </option>
        {ready &&
          options.data?.map((o) => (
            <option key={o.id} value={o.id}>
              {o.label}
            </option>
          ))}
      </select>
      {ready && options.data?.length === 20 && (
        <small>Показаны первые 20 результатов. Уточните поиск.</small>
      )}
      <Feedback error={options.error} busy={options.isFetching} />
    </>
  )
}

function Permissions({ id, shared }: { id: string; shared: boolean }) {
  const path = '/documents/' + id + '/acl'
  const { rows, controls } = useList<Schema['GrantInfo']>(path)
  const revoke = useAction()
  return (
    <>
      <b>Персональный и групповой доступ</b>
      {rows.map((g) => (
        <div key={g.kind + g.recipient_id} className="bar" role="group" aria-label={g.label}>
          <span>
            {g.kind === 'group' ? 'Группа · ' : ''}
            {g.label}
          </span>
          <button
            disabled={revoke.isPending}
            onClick={() => {
              if (confirm('Отозвать это разрешение? Другие разрешения сохранятся.'))
                revoke.mutate(() => api(path + '/' + g.kind + '/' + g.recipient_id, 'DELETE'))
            }}
          >
            Отозвать
          </button>
        </div>
      ))}
      {controls}
      {shared && <small>Пока включён общий доступ, все участники могут читать документ.</small>}
      <Feedback error={revoke.error} />
    </>
  )
}

export function Access({
  ids,
  editor,
  document,
  done,
}: {
  ids: string[]
  editor: boolean
  document?: Schema['Details']
  done: () => void
}) {
  const [kind, setKind] = useState<Kind>('user')
  const change = useAction()
  function apply(target: Kind, enabled: boolean, recipient?: HTMLOptionElement) {
    const name = recipient
      ? (target === 'user' ? 'Пользователь · ' : 'Группа · ') + recipient.text
      : 'Вся организация, включая будущих участников'
    const action = enabled ? 'Предоставить доступ' : 'Отозвать разрешение'
    if (
      !confirm(
        action + '?\n' + name + '\nДокументов: ' + ids.length + '. Все версии, включая будущие.',
      )
    )
      return
    const body: Change = {
      document_ids: ids,
      kind: target,
      recipient_id: recipient?.value,
      enabled,
    }
    change.mutate(() => api('/documents/access', 'PUT', body), { onSuccess: done })
  }
  return (
    <div className="stack">
      <small>
        Чтение и скачивание всех версий, включая будущие. Остальные разрешения сохранятся.
      </small>
      {document && (
        <div className="bar">
          <span>
            {document.organization_read ? 'Доступен всей организации' : 'Общий доступ выключен'}
          </span>
          <button
            disabled={change.isPending}
            onClick={() => apply('organization', !document.organization_read)}
          >
            {document.organization_read ? 'Отключить' : 'Открыть всей организации'}
          </button>
        </div>
      )}
      <form
        className="stack"
        onSubmit={(e) => {
          e.preventDefault()
          const target = e.currentTarget.elements.namedItem('target') as HTMLSelectElement | null
          if (kind !== 'organization' && !target?.value) return
          const submit = (e.nativeEvent as SubmitEvent).submitter
          apply(kind, submit?.getAttribute('value') !== 'revoke', target?.selectedOptions[0])
        }}
      >
        <select
          aria-label="Получатель"
          value={kind}
          onChange={(e) => setKind(e.target.value as Kind)}
        >
          <option value="user">Пользователь</option>
          <option value="group">Группа</option>
          {!document && <option value="organization">Вся организация</option>}
        </select>
        {kind === 'organization' ? (
          <small>Доступ для всех текущих и будущих участников организации.</small>
        ) : (
          <RecipientPicker key={kind} kind={kind} editor={editor} />
        )}
        <div className="wrap">
          <button className="primary" disabled={change.isPending}>
            Предоставить доступ
          </button>
          {!document && (
            <button className="danger" value="revoke" disabled={change.isPending}>
              Отозвать разрешение
            </button>
          )}
        </div>
      </form>
      <Feedback busy={change.isPending} error={change.error} />
      {document && <Permissions id={document.id} shared={document.organization_read} />}
    </div>
  )
}
