import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useMutation } from '@tanstack/react-query'
import { LogOut, Plus, Trash2 } from 'lucide-react'
import { api, cache, signOut, type Schema } from './api'
import { CopyText, date, Feedback, Modal, roles, useAction, useList } from './ui'
import { RecipientPicker } from './Sharing'
import type { WithUser } from './Documents'

export function SettingsPage({ me }: WithUser) {
  const { rows, controls } = useList<Schema['SessionInfo']>('/auth/sessions')
  const revoke = useAction()
  const navigate = useNavigate()
  const logout = useMutation({
    mutationFn: () => api('/auth/logout', 'POST'),
    onSettled: () => {
      navigate('/', { replace: true })
      signOut()
    },
  })
  return (
    <section className="page">
      <h1>Настройки</h1>
      <div className="panel stack">
        <div className="bar">
          <b>{me.email}</b>
          <button disabled={logout.isPending} onClick={() => logout.mutate()}>
            <LogOut />
            Выйти
          </button>
        </div>
        <span>{roles[me.role]}</span>
        <div>
          ID организации <CopyText value={me.tenant_id} />
          <small>{me.tenant_id}</small>
        </div>
        <div>
          ID пользователя <CopyText value={me.user_id} />
          <small>{me.user_id}</small>
        </div>
      </div>
      <h2>Активные сессии</h2>
      {rows.map((s) => (
        <div key={s.id} className="line bar">
          <div>
            {date(s.created_at)}
            <small>До {date(s.expires_at)}</small>
          </div>
          {s.id === me.session_id ? (
            'Текущая'
          ) : (
            <button
              disabled={revoke.isPending}
              onClick={() => revoke.mutate(() => api('/auth/sessions/' + s.id, 'DELETE'))}
            >
              Завершить
            </button>
          )}
        </div>
      ))}
      <Feedback error={revoke.error} />
      {controls}
    </section>
  )
}
function Members({ me }: WithUser) {
  const { rows, controls } = useList<Schema['Member']>('/admin/members')
  const action = useAction()
  const options = me.role === 'owner' ? ['viewer', 'editor', 'admin'] : ['viewer', 'editor']
  return (
    <>
      <Feedback error={action.error} busy={action.isPending} />
      {rows.map((m) => {
        const path = '/admin/members/' + m.user_id
        function patch(change: Schema['ChangeMember']) {
          if (confirm('Изменить доступ для ' + m.email + '? Активные сессии будут отозваны.'))
            action.mutate(() => api(path, 'PATCH', change))
        }
        return (
          <div key={m.user_id} className="line bar">
            <div>
              <b>{m.email}</b>
              <CopyText value={m.user_id} />
              <small>
                {roles[m.role]} {m.blocked ? '· Заблокирован' : ''}
              </small>
            </div>
            {options.includes(m.role) && (
              <div className="wrap">
                <select
                  aria-label={'Роль ' + m.email}
                  value={m.role}
                  disabled={action.isPending}
                  onChange={(e) => patch({ role: e.target.value as Schema['Invite']['role'] })}
                >
                  {options.map((r) => (
                    <option key={r} value={r}>
                      {roles[r]}
                    </option>
                  ))}
                </select>
                <button disabled={action.isPending} onClick={() => patch({ blocked: !m.blocked })}>
                  {m.blocked ? 'Разблокировать' : 'Заблокировать'}
                </button>
                <button
                  title="Завершить сессии"
                  disabled={action.isPending}
                  onClick={() => {
                    if (confirm('Завершить сессии участника?'))
                      action.mutate(() => api(path + '/sessions', 'DELETE'))
                  }}
                >
                  <LogOut />
                </button>
              </div>
            )}
          </div>
        )
      })}
      {controls}
    </>
  )
}
function Invitations({ me }: WithUser) {
  const path = '/admin/invitations'
  const { rows, controls } = useList<Schema['InvitationInfo']>(path)
  const cancel = useAction()
  const invite = useMutation({
    mutationFn: (body: FormData) =>
      api<Schema['InvitationToken']>(path, 'POST', Object.fromEntries(body)),
    onSuccess: () => cache.invalidateQueries(),
  })
  return (
    <>
      <form
        className="wrap"
        onSubmit={(e) => {
          e.preventDefault()
          invite.mutate(new FormData(e.currentTarget))
        }}
      >
        <input name="email" placeholder="Электронная почта" type="email" required />
        <select aria-label="Роль" name="role">
          <option value="viewer">Читатель</option>
          <option value="editor">Редактор</option>
          {me.role === 'owner' && <option value="admin">Администратор</option>}
        </select>
        <button className="primary" disabled={invite.isPending}>
          Пригласить
        </button>
      </form>
      {invite.data && (
        <Modal title="Код приглашения" close={() => invite.reset()}>
          <p>Передайте код получателю по защищённому каналу. Он отображается один раз.</p>
          <code>{invite.data.token}</code>
          <CopyText value={invite.data.token} />
        </Modal>
      )}
      <Feedback error={cancel.error ?? invite.error} />
      {rows.map((i) => (
        <div className="line bar" key={i.id}>
          <div>
            {i.email} · {roles[i.role]}
            <small>До {date(i.expires_at)}</small>
          </div>
          <button
            disabled={cancel.isPending}
            onClick={() => cancel.mutate(() => api(path + '/' + i.id, 'DELETE'))}
          >
            Отменить
          </button>
        </div>
      ))}
      {controls}
    </>
  )
}
function GroupMembers({ id, me }: { id: string } & WithUser) {
  const path = '/admin/groups/' + id + '/members'
  const { rows, controls } = useList<Schema['Member']>(path)
  const action = useAction()
  return (
    <>
      <form
        className="stack"
        onSubmit={(e) => {
          e.preventDefault()
          const form = e.currentTarget
          const user = new FormData(form).get('target')
          if (user)
            action.mutate(() => api(path + '/' + user, 'PUT'), { onSuccess: () => form.reset() })
        }}
      >
        <RecipientPicker kind="user" forGroup />
        <button disabled={action.isPending}>
          <Plus />
          Добавить
        </button>
      </form>
      <Feedback error={action.error} />
      {rows.map((m) => (
        <div className="bar line" key={m.user_id}>
          {m.email}
          {(me.role === 'owner' || ['editor', 'viewer'].includes(m.role)) && (
            <button
              disabled={action.isPending}
              onClick={() => action.mutate(() => api(path + '/' + m.user_id, 'DELETE'))}
            >
              Исключить
            </button>
          )}
        </div>
      ))}
      {controls}
    </>
  )
}
function Groups({ me }: WithUser) {
  const path = '/admin/groups'
  const { rows, controls } = useList<Schema['GroupInfo']>(path)
  const [group, setGroup] = useState<Schema['GroupInfo']>()
  const action = useAction()
  return (
    <>
      <form
        className="row"
        onSubmit={(e) => {
          e.preventDefault()
          const form = e.currentTarget
          const name = new FormData(form).get('name')
          action.mutate(() => api(path, 'POST', { name }), { onSuccess: () => form.reset() })
        }}
      >
        <input name="name" required maxLength={100} placeholder="Название группы" />
        <button disabled={action.isPending}>Создать</button>
      </form>
      <Feedback error={action.error} />
      {group && (
        <Modal title={group.name} close={() => setGroup(undefined)}>
          <GroupMembers id={group.id} me={me} />
        </Modal>
      )}
      {rows.map((g) => (
        <div className="line bar" key={g.id}>
          <div>
            <b>{g.name}</b>
            <CopyText value={g.id} />
          </div>
          <div className="row">
            <button onClick={() => setGroup(g)}>Состав</button>
            {me.role === 'owner' && (
              <button
                title="Удалить группу"
                disabled={action.isPending}
                onClick={() => {
                  if (confirm('Удалить группу и её права доступа?'))
                    action.mutate(() => api(path + '/' + g.id, 'DELETE'))
                }}
              >
                <Trash2 />
              </button>
            )}
          </div>
        </div>
      ))}
      {controls}
    </>
  )
}
function Transfers() {
  const { rows, controls } = useList<Schema['DocumentInfo']>('/admin/documents')
  const [doc, setDoc] = useState<Schema['DocumentInfo']>()
  const action = useAction()
  return (
    <>
      {rows.map((d) => (
        <div key={d.id} className="bar line">
          <div>
            <b>{d.title}</b>
            <small>Владелец · {d.owner_id}</small>
          </div>
          <button
            onClick={() => {
              action.reset()
              setDoc(d)
            }}
          >
            Передать
          </button>
        </div>
      ))}
      {controls}
      {doc && (
        <Modal title="Передача документа" close={() => setDoc(undefined)}>
          <p>{doc.title}</p>
          <p className="notice">
            Передать можно только документ заблокированного участника. Все выданные права на него
            будут отозваны.
          </p>
          <form
            className="stack"
            onSubmit={(e) => {
              e.preventDefault()
              const owner_id = String(new FormData(e.currentTarget).get('owner_id'))
              if (confirm('Передать документ новому владельцу и отозвать доступ?'))
                action.mutate(
                  () =>
                    api('/admin/documents/' + doc.id + '/transfer', 'POST', {
                      owner_id,
                      previous_owner_id: doc.owner_id,
                    }),
                  { onSuccess: () => setDoc(undefined) },
                )
            }}
          >
            <label>
              UUID нового владельца
              <input name="owner_id" required pattern="[0-9a-fA-F\-]{36}" />
            </label>
            <Feedback error={action.error} />
            <button className="primary" disabled={action.isPending}>
              Передать
            </button>
          </form>
        </Modal>
      )}
    </>
  )
}
function Audit() {
  const { rows, controls } = useList<Schema['Event']>('/admin/audit')
  return (
    <>
      {rows.map((e) => (
        <details key={e.id} className="line">
          <summary>
            {e.action} · {date(e.created_at)}
          </summary>
          <p>Инициатор · {e.actor_id ?? '—'}</p>
          <p>Объект · {e.target_id ?? '—'}</p>
          <p>Ресурс · {e.resource_id ?? '—'}</p>
        </details>
      ))}
      {controls}
    </>
  )
}
function Tenants() {
  const { rows, controls } = useList<Schema['TenantInfo']>('/admin/tenants')
  const action = useAction()
  return (
    <>
      <Feedback error={action.error} />
      {rows.map((t) => (
        <div key={t.id} className="line bar">
          <div>
            {t.name}
            <small>{t.id}</small>
          </div>
          <button
            disabled={action.isPending}
            onClick={() => {
              if (confirm('Изменить доступ организации ' + t.name + '?'))
                action.mutate(() =>
                  api('/admin/tenants/' + t.id, 'PATCH', { suspended: !t.suspended }),
                )
            }}
          >
            {t.suspended ? 'Возобновить' : 'Приостановить'}
          </button>
        </div>
      ))}
      {controls}
    </>
  )
}
export function Admin({ me }: WithUser) {
  const tabs = [
    ...(['owner', 'admin'].includes(me.role)
      ? [
          { name: 'Участники', view: <Members me={me} /> },
          { name: 'Приглашения', view: <Invitations me={me} /> },
          { name: 'Группы', view: <Groups me={me} /> },
          { name: 'Документы', view: <Transfers /> },
          { name: 'Журнал действий', view: <Audit /> },
        ]
      : []),
    ...(me.is_superadmin ? [{ name: 'Организации', view: <Tenants /> }] : []),
  ]
  const [tab, setTab] = useState(0)
  return (
    <section className="page">
      <h1>Управление</h1>
      <div className="wrap tabs">
        {tabs.map((t, i) => (
          <button key={t.name} aria-pressed={i === tab} onClick={() => setTab(i)}>
            {t.name}
          </button>
        ))}
      </div>
      {tabs[tab]?.view}
    </section>
  )
}

export function Analytics() {
  const { rows, controls } = useList<Schema['EvaluationResult']>('/evaluation/results')
  const run = useAction()
  const [refusal, setRefusal] = useState(false)
  return (
    <section className="page">
      <h1>Аналитика RAG</h1>
      <p className="muted">Ваши отчёты об оценке качества ответов</p>
      <details className="panel">
        <summary>Новая проверка</summary>
        <form
          className="stack"
          onSubmit={(e) => {
            e.preventDefault()
            const f = new FormData(e.currentTarget)
            const id = refusal ? null : f.get('id')
            const body = {
              dataset: 'web',
              grading: f.get('grading'),
              options: {
                mode: f.get('mode') === 'semantic' ? 'semantic' : 'hybrid',
                rerank: f.get('mode') !== 'semantic',
                agentic: f.get('mode') === 'agentic',
              },
              cases: [
                {
                  name: 'question',
                  question: f.get('question'),
                  reference_answer: id ? f.get('answer') : null,
                  relevant_document_ids: id ? [id] : [],
                },
              ],
            }
            run.mutate(() => api('/evaluation/run', 'POST', body))
          }}
        >
          <label>
            Вопрос
            <input required maxLength={2000} name="question" />
          </label>
          <label className="row">
            <input
              type="checkbox"
              checked={refusal}
              onChange={(e) => setRefusal(e.target.checked)}
            />
            Ожидается отказ от ответа
          </label>
          {!refusal && (
            <>
              <label>
                UUID документа
                <input required name="id" pattern="[0-9a-fA-F\-]{36}" />
              </label>
              <label>
                Эталонный ответ
                <input required maxLength={2000} name="answer" />
              </label>
            </>
          )}
          <select name="mode" aria-label="Режим RAG">
            <option value="semantic">Обычный RAG</option>
            <option value="advanced">Advanced RAG</option>
            <option value="agentic">Agentic RAG</option>
          </select>
          <select name="grading" aria-label="Метод оценки">
            <option value="lexical">Лексическая оценка</option>
            <option value="llm">Проверка LLM</option>
          </select>
          <button disabled={run.isPending}>Запустить</button>
          <Feedback error={run.error} busy={run.isPending} />
        </form>
      </details>
      {rows.map((r) => (
        <article className="line" key={r.id}>
          <h2>
            {r.dataset} · {r.llm_model}
          </h2>
          <p>
            {date(r.created_at)} · {r.mode} · Top {r.top_k} · {r.grading}
          </p>
          <div className="grid">
            {Object.entries(r.metrics).map(
              ([name, value]) =>
                value != null && (
                  <div className="metric" key={name}>
                    <small>{name}</small>
                    <b>{(value * 100).toFixed(1)}%</b>
                    <progress value={value} />
                  </div>
                ),
            )}
          </div>
          {r.cases.map((c) => (
            <small key={c.name}>
              {c.name} · {c.elapsed_ms} мс {c.reason}
            </small>
          ))}
        </article>
      ))}
      {controls}
    </section>
  )
}
