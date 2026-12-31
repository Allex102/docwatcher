import { useState, useRef, useEffect } from 'react'
import { useMutation } from '@tanstack/react-query'
import { useLocation, Link } from 'react-router-dom'
import {
  ArrowUp,
  ArrowUpRight,
  BookOpenCheck,
  FileText,
  Files,
  Lightbulb,
  Paperclip,
  PenLine,
  Search,
  SlidersHorizontal,
  X,
} from 'lucide-react'
import { api, cache, type Schema } from './api'
import { CopyText, date, Feedback, FileName, Modal, useList } from './ui'
import { Orb } from './Orb'
import { Reader } from './Reader'

type Source = Schema['Citation'] | Schema['Passage']
type Profile = 'semantic' | 'advanced' | 'agentic' | 'extractive'
export function question(
  text: string,
  mode: Profile,
  document_id?: string,
  compare_versions?: [number, number],
): Schema['Question'] {
  const agentic = mode === 'agentic' || !!compare_versions
  const hybrid = agentic || mode === 'advanced'
  return {
    question: text.trim(),
    mode: hybrid ? 'hybrid' : 'semantic',
    top_k: 5,
    rerank: hybrid,
    agentic,
    extractive: mode === 'extractive',
    document_id,
    compare_versions,
  }
}
function SourceView({ source, close }: { source: Source; close: () => void }) {
  return (
    <Modal title={source.filename} wide close={close}>
      <blockquote>{'quote' in source ? source.quote : source.content}</blockquote>
      {source.page_number && <small>Страница {source.page_number}</small>}
      <Reader source={source} start={source.page_number ?? 1} />
      <Link className="link" to={'/documents/' + source.document_id}>
        Карточка документа <ArrowUpRight />
      </Link>
    </Modal>
  )
}
export function Answer({ answer }: { answer: Schema['Answer'] }) {
  const [active, setActive] = useState<Source>()
  return (
    <article className="answer">
      <div className="bar">
        <strong className="row">
          <BookOpenCheck />
          DocWatcher
        </strong>
        <CopyText value={answer.answer} />
      </div>
      {answer.has_conflict && (
        <p className="notice">В источниках есть противоречия. Проверьте обе версии.</p>
      )}
      {answer.insufficient_context && (
        <p className="notice">Недостаточно подтверждённых данных для ответа.</p>
      )}
      <div className="prose">
        {answer.answer.split(/(\[\d+\])/g).map((part, i) => {
          const source = i % 2 ? answer.sources[Number(part.slice(1, -1)) - 1] : null
          return source ? (
            <button key={i} className="cite" onClick={() => setActive(source)}>
              {part}
            </button>
          ) : (
            part
          )
        })}
      </div>
      {!!answer.sources.length && (
        <>
          <small>Источники · {answer.sources.length}</small>
          <div className="sources">
            {answer.sources.map((s, i) => (
              <button key={i} onClick={() => setActive(s)}>
                <FileName name={s.filename} />
                <small>
                  [{i + 1}] · Версия {s.version}
                  {s.page_number ? ' · Стр. ' + s.page_number : ''}
                </small>
              </button>
            ))}
          </div>
        </>
      )}
      {active && <SourceView source={active} close={() => setActive(undefined)} />}
    </article>
  )
}
function Picker({ select, close }: { select: (d: Schema['Summary']) => void; close: () => void }) {
  const { rows, controls } = useList<Schema['Summary']>('/documents')
  return (
    <Modal title="Выберите источник" close={close}>
      <div className="stack">
        {rows.map((d) => (
          <button key={d.id} onClick={() => select(d)}>
            <FileName name={d.title} />
          </button>
        ))}
        {controls}
        <Link className="link" to="/documents">
          Загрузить документ
        </Link>
      </div>
    </Modal>
  )
}
const ideas = [
  { title: 'Сделать выжимку', text: 'Кратко изложи основные положения документа.', Icon: FileText },
  {
    title: 'Найти различия',
    text: 'Какие расхождения есть в документах по теме ',
    Icon: Lightbulb,
  },
  { title: 'Составить список', text: 'Перечисли ключевые требования к ', Icon: PenLine },
]
export function Chat({
  me,
  doc,
  compare,
}: {
  me: Schema['Profile']
  doc?: Schema['Summary']
  compare?: [number, number]
}) {
  const [mode, setMode] = useState<Profile>(compare ? 'agentic' : 'semantic')
  const [text, setText] = useState('')
  const input = useRef<HTMLTextAreaElement>(null)
  const [picked, setPicked] = useState<Schema['Summary']>()
  const [choosing, setChoosing] = useState(false)
  const target = doc ?? picked
  const [turns, setTurns] = useState<{ question: string; response: Schema['Answer'] }[]>([])
  const last = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (turns.length) last.current?.scrollIntoView({ block: 'start' })
  }, [turns])
  const ask = useMutation({
    mutationFn: (payload: Schema['Question']) =>
      api<Schema['Answer']>('/chat/completions', 'POST', payload),
    onSuccess: (response, payload) => {
      setTurns((prev) => [...prev, { question: payload.question, response }])
      setText('')
      void cache.invalidateQueries({
        predicate: (q) => String(q.queryKey[0]).startsWith('/chat/history'),
      })
    },
  })
  const initial = !doc && ask.isIdle
  return (
    <section className={doc ? 'embedded' : 'chat ' + (initial ? 'glow' : '')}>
      <div className="desk">
        {initial && (
          <div className="welcome">
            <Orb />
            <h1>Привет, {me.email.split('@')[0]}!</h1>
            <p>Что хотите узнать из документов?</p>
          </div>
        )}
        {doc && <h2>{compare ? 'Сравнение версий ' + compare.join(' и ') : 'Чат с документом'}</h2>}
        {turns.map((t, i) => (
          <div key={i} className="turn" ref={i === turns.length - 1 ? last : undefined}>
            <div className="bubble">{t.question}</div>
            <Answer answer={t.response} />
          </div>
        ))}
        {ask.isPending && <div className="bubble">{ask.variables.question}</div>}
        <Feedback busy={ask.isPending} error={ask.error}>
          Ищу подтверждения в документах…
        </Feedback>
        {!!turns.length && (
          <small className="hint">
            Каждый вопрос обрабатывается отдельно. Укажите все важные детали.
          </small>
        )}
        <form
          className="prompt"
          onSubmit={(e) => {
            e.preventDefault()
            if (text.trim() && !ask.isPending) ask.mutate(question(text, mode, target?.id, compare))
          }}
        >
          <textarea
            ref={input}
            aria-label="Вопрос"
            disabled={ask.isPending}
            placeholder={doc ? 'Задайте вопрос по документу…' : 'Спросите DocWatcher о чём угодно…'}
            value={text}
            maxLength={2000}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault()
                e.currentTarget.form?.requestSubmit()
              }
            }}
          />
          <div className="bar">
            {!doc && (
              <button
                type="button"
                className="plain pick"
                disabled={ask.isPending}
                onClick={() => (picked ? setPicked(undefined) : setChoosing(true))}
              >
                {picked ? <X /> : <Paperclip />}
                <span>{picked?.title ?? 'Все документы'}</span>
              </button>
            )}
            <select
              aria-label="Режим ответа"
              value={mode}
              disabled={!!compare || ask.isPending}
              onChange={(e) => setMode(e.target.value as Profile)}
            >
              <option value="semantic">Обычный RAG</option>
              <option value="advanced">Advanced RAG</option>
              <option value="agentic">Agentic RAG</option>
              <option value="extractive">Только цитаты</option>
            </select>
            <button
              className="primary send"
              aria-label="Отправить"
              disabled={!text.trim() || ask.isPending}
            >
              <ArrowUp />
            </button>
          </div>
        </form>
        {initial && (
          <div className="starters">
            {ideas.map(({ title, text, Icon }) => (
              <button
                key={title}
                onClick={() => {
                  setText(text)
                  input.current?.focus()
                }}
              >
                <span className="bar">
                  <Icon />
                  <ArrowUpRight />
                </span>
                {title}
              </button>
            ))}
          </div>
        )}
        {choosing && (
          <Picker
            select={(d) => {
              setPicked(d)
              setChoosing(false)
            }}
            close={() => setChoosing(false)}
          />
        )}
      </div>
    </section>
  )
}
export function HistoryPage() {
  const { rows, controls } = useList<Schema['HistoryItem']>('/chat/history')
  const location = useLocation()
  const [selected, setSelected] = useState<string | undefined>(location.state?.id)
  return (
    <section className="page">
      <h1>История запросов</h1>
      {rows.map((h) => (
        <div key={h.id} className="line">
          <button
            className="plain expand"
            onClick={() => setSelected(selected === h.id ? undefined : h.id)}
          >
            <b>{h.question}</b>
            <small>{date(h.created_at)}</small>
          </button>
          {selected === h.id && <Answer answer={h.response} />}
        </div>
      ))}
      {controls}
    </section>
  )
}
export function SearchPage() {
  const [active, setActive] = useState<Source>()
  const [mode, setMode] = useState<Schema['Search']['mode']>('semantic')
  const [format, setFormat] = useState<Schema['Search']['format']>(null)
  const search = useMutation({
    mutationFn: (params: Schema['Search']) => api<Schema['Passage'][]>('/search', 'POST', params),
  })
  return (
    <section className="page">
      <h1>Поиск по документам</h1>
      <form
        className="stack panel"
        onSubmit={(e) => {
          e.preventDefault()
          const form = new FormData(e.currentTarget)
          const num = (key: string) => (form.get(key) ? Number(form.get(key)) : undefined)
          search.mutate({
            query: String(form.get('query')).trim(),
            mode,
            format,
            filename: String(form.get('filename')).trim() || undefined,
            top_k: num('top_k') ?? 5,
            rerank: form.has('rerank'),
            page_from: num('from'),
            page_to: num('to'),
            min_score: num('score'),
          })
        }}
      >
        <div className="row">
          <input
            type="search"
            aria-label="Поисковый запрос"
            name="query"
            placeholder="Что хотите найти?"
            required
            maxLength={2000}
          />
          <button className="primary" disabled={search.isPending}>
            <Search />
            Найти
          </button>
        </div>
        <div className="wrap">
          <select
            aria-label="Режим поиска"
            value={mode}
            onChange={(e) => setMode(e.target.value as typeof mode)}
          >
            <option value="semantic">Семантический</option>
            <option value="hybrid">Гибридный</option>
            <option value="keyword">По словам</option>
          </select>
          <select
            aria-label="Формат"
            value={format ?? ''}
            onChange={(e) => setFormat((e.target.value as typeof format) || null)}
          >
            <option value="">Все форматы</option>
            <option value="pdf">PDF</option>
            <option value="txt">TXT</option>
            <option value="docx">DOCX</option>
          </select>
          <label className="row">
            <input name="rerank" type="checkbox" />
            Реранкер
          </label>
        </div>
        <details>
          <summary>
            <SlidersHorizontal /> Фильтры
          </summary>
          <div className="grid">
            <label>
              Имя файла
              <input name="filename" maxLength={255} />
            </label>
            <label>
              Фрагментов
              <input name="top_k" type="number" defaultValue="5" min="1" max="20" />
            </label>
            {mode !== 'keyword' && (
              <label>
                Мин. сходство
                <input name="score" type="number" step=".01" min="-1" max="1" />
              </label>
            )}
            {format === 'pdf' && (
              <>
                <label>
                  Со страницы
                  <input name="from" type="number" min="1" max="5000" />
                </label>
                <label>
                  По страницу
                  <input name="to" type="number" min="1" max="5000" />
                </label>
              </>
            )}
          </div>
        </details>
      </form>
      <Feedback busy={search.isPending} error={search.error} />
      {search.data?.length === 0 && <p>Ничего не найдено</p>}
      {search.data?.map((hit) => (
        <article key={hit.chunk_id} className="line">
          <button className="plain" onClick={() => setActive(hit)}>
            <Files />
            {hit.filename} · v{hit.version}
            {hit.page_number ? ' · стр. ' + hit.page_number : ''}
          </button>
          <p className="prose">{hit.content}</p>
          <small>
            {hit.score_type} · {hit.score.toFixed(4)}
          </small>
        </article>
      ))}
      {active && <SourceView source={active} close={() => setActive(undefined)} />}
    </section>
  )
}
