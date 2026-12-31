import { useState, useRef, useEffect } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { useParams, Link } from 'react-router-dom'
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
  Square,
} from 'lucide-react'
import { api, ApiError, cache, chatStream, type Schema } from './api'
import { CopyText, date, Feedback, FileName, Modal, useList } from './ui'
import { AttachmentPicker, Attachments, type Attachment } from './AttachmentPicker'
import { Orb } from './Orb'
import { Reader } from './Reader'

type Source = Schema['Citation'] | Schema['Passage']
type Profile = 'semantic' | 'advanced' | 'agentic' | 'extractive' | 'summary'
export function question(
  text: string,
  mode: Profile,
  scope?: string | string[],
  compare_versions?: [number, number],
): Schema['Question'] {
  const files = typeof scope === 'string' ? [scope] : (scope ?? [])
  const agentic = mode === 'agentic' || !!compare_versions
  const hybrid = agentic || mode === 'advanced'
  return {
    question: text.trim(),
    mode: hybrid ? 'hybrid' : 'semantic',
    top_k: 5,
    rerank: hybrid,
    agentic,
    summarize: mode === 'summary' && !compare_versions,
    extractive: mode === 'extractive',
    document_id: files.length === 1 ? files[0] : undefined,
    document_ids: files.length > 1 ? files : undefined,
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
const refusals: Record<NonNullable<Schema['Answer']['reason']>, string> = {
  no_results:
    'Подходящих фрагментов не найдено. Уточните вопрос или проверьте, завершена ли индексация.',
  context_limit:
    'Текст не помещается в контекст модели. Задайте вопрос о конкретном разделе в обычном режиме.',
  generation_limit: 'Ответ превысил лимит длины. Попробуйте запросить меньше пунктов.',
  invalid_response: 'Модель вернула ответ в неверном формате. Попробуйте повторить запрос.',
  insufficient_evidence:
    'В найденных фрагментах нет подтверждения. Уточните вопрос или выберите другой документ.',
  invalid_citation: 'Не удалось проверить цитаты в ответе. Попробуйте задать более узкий вопрос.',
  numeric_mismatch:
    'Числа, даты или единицы измерения в ответе не совпали с источником. Уточните нужный показатель.',
}
const citationIssues: Record<NonNullable<Schema['Answer']['citation_issue']>, string> = {
  source_out_of_range: 'Модель сослалась на неизвестный фрагмент. Попробуйте уточнить вопрос.',
  quote_not_found:
    'Цитата модели не найдена в указанном фрагменте. Попробуйте запросить один факт.',
  embedded_reference:
    'В цитате есть ссылки, которые можно спутать с номерами источников. Попробуйте обычный режим.',
  unsupported_conflict: 'Не удалось подтвердить противоречие цитатами из разных документов.',
}
export function Answer({ answer }: { answer: Schema['Answer'] }) {
  const [active, setActive] = useState<Source>()
  const refusal = answer.citation_issue
    ? citationIssues[answer.citation_issue]
    : answer.reason && refusals[answer.reason]
  return (
    <article className="answer">
      <div className="bar">
        <strong className="row">
          <BookOpenCheck />
          DocWatcher
        </strong>
        <CopyText value={refusal || answer.answer} />
      </div>
      {answer.has_conflict && (
        <p className="notice">В источниках есть противоречия. Проверьте обе версии.</p>
      )}
      {answer.insufficient_context ? (
        <p className="notice">{refusal || answer.answer}</p>
      ) : (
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
      )}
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
const summaryText = 'Кратко изложи основные положения выбранных документов.'
const comparisonText =
  'В чём различаются требования к срокам и ответственным в выбранных документах?'
const ideas = [
  { title: 'Сделать выжимку', text: summaryText, Icon: FileText, summary: true },
  {
    title: 'Найти различия',
    text: comparisonText,
    comparison: true,
    Icon: Lightbulb,
  },
  {
    title: 'Составить список',
    text: 'Перечисли ключевые требования, сроки и ответственных, указанных в документе.',
    Icon: PenLine,
  },
]
type Turn = { id?: string; question: string; response: Schema['Answer'] }
const stages: Record<string, string> = {
  memory: 'Уточняю вопрос по истории…',
  search: 'Ищу подтверждения в документах…',
  generation: 'Формирую ответ…',
  retry: 'Повторно формирую ответ и проверяю цитаты…',
  validation: 'Проверяю источники и доступ…',
}
export function Conversation({ me }: { me: Schema['Profile'] }) {
  const { id } = useParams()
  const path = '/chat/history/' + encodeURIComponent(id!)
  const turns = useQuery({
    queryKey: [path],
    queryFn: ({ signal }) => api<Schema['HistoryItem'][]>(path, 'GET', undefined, signal),
    gcTime: 0,
    staleTime: 0,
  })
  if (turns.isPending || turns.error)
    return (
      <section className="page">
        <Feedback busy={turns.isPending} error={turns.error} />
      </section>
    )
  return <Chat key={id} me={me} history={turns.data} />
}
export function Chat({
  me,
  doc,
  compare,
  history = [],
}: {
  history?: Turn[]
  me: Schema['Profile']
  doc?: Schema['Summary']
  compare?: [number, number]
}) {
  const [mode, setMode] = useState<Profile>(compare ? 'agentic' : 'semantic')
  const [text, setText] = useState('')
  const input = useRef<HTMLTextAreaElement>(null)
  const [picked, setPicked] = useState<Attachment[]>([])
  const [choosing, setChoosing] = useState<'pick' | 'summary' | 'compare' | null>(null)
  const files = doc ? [doc] : picked
  const [turns, setTurns] = useState<Turn[]>(history)
  const [progress, setProgress] = useState('')
  const controller = useRef<AbortController | null>(null)
  useEffect(() => () => controller.current?.abort(), [])
  const last = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (turns.length) last.current?.scrollIntoView({ block: 'start' })
  }, [turns])
  const ask = useMutation({
    mutationFn: (payload: Schema['Question']) => {
      const abort = new AbortController()
      controller.current = abort
      let stage = stages.search
      setProgress(stage)
      return chatStream(payload, abort.signal, (name, count) => {
        if (name === 'delta') setProgress(stage + ' · ' + count)
        else {
          stage = stages[name] ?? stages.search
          setProgress(stage)
        }
      })
    },
    onError: (error) => {
      if (error instanceof ApiError && [403, 404, 409].includes(error.status)) {
        setTurns([])
        void cache.invalidateQueries({
          predicate: (q) => String(q.queryKey[0]).startsWith('/chat/history'),
        })
      }
    },
    onSuccess: (reply, payload) => {
      setTurns((prev) => [
        ...(payload.summarize ? [] : prev),
        { question: payload.question, ...reply },
      ])
      setText('')
      if (payload.summarize) setMode('semantic')
      void cache.invalidateQueries({
        predicate: (q) => String(q.queryKey[0]).startsWith('/chat/history'),
      })
    },
  })
  const initial = !doc && !turns.length && !ask.isPending
  function selectDocs(next: Attachment[]) {
    setPicked(next)
    if (!next.length && mode === 'summary') setMode('semantic')
    setTurns([])
    ask.reset()
  }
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
        <Feedback busy={ask.isPending} error={ask.error?.name === 'AbortError' ? null : ask.error}>
          {progress}
        </Feedback>
        {!!turns.length && (
          <div className="bar hint">
            <small>
              {mode === 'summary'
                ? 'Выжимка начнёт новый диалог по документу.'
                : turns.at(-1)?.id
                  ? 'Для уточнений учитываются до трёх последних вопросов и ответов.'
                  : 'Вопросы обрабатываются отдельно.'}
            </small>
            <button
              type="button"
              className="link"
              disabled={ask.isPending}
              onClick={() => selectDocs(picked)}
            >
              Новый диалог
            </button>
          </div>
        )}
        <form
          className="prompt"
          onSubmit={(e) => {
            e.preventDefault()
            if (text.trim() && !ask.isPending)
              ask.mutate({
                ...question(
                  text,
                  mode,
                  files.map((d) => d.id),
                  compare,
                ),
                reply_to: mode === 'summary' ? undefined : turns.at(-1)?.id,
              })
          }}
        >
          {!doc && (
            <Attachments
              files={picked}
              disabled={ask.isPending}
              remove={(id) => selectDocs(picked.filter((d) => d.id !== id))}
            />
          )}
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
                onClick={() => setChoosing('pick')}
                aria-label="Прикрепить документы"
              >
                <Paperclip />
                <span>{picked.length ? 'Выбрано · ' + picked.length : 'Все документы'}</span>
              </button>
            )}
            <select
              aria-label="Режим ответа"
              value={mode}
              disabled={!!compare || ask.isPending}
              onChange={(e) => {
                setMode(e.target.value as Profile)
                if (e.target.value === 'summary' && !text.trim()) setText(summaryText)
              }}
            >
              {files.length > 0 && !compare && <option value="summary">Выжимка</option>}
              <option value="semantic">Обычный RAG</option>
              <option value="advanced">Advanced RAG</option>
              <option value="agentic">Agentic RAG</option>
              <option value="extractive">Только цитаты</option>
            </select>
            {ask.isPending ? (
              <button
                type="button"
                className="primary send"
                aria-label="Остановить"
                onClick={() => controller.current?.abort()}
              >
                <Square />
              </button>
            ) : (
              <button
                className="primary send"
                aria-label="Отправить"
                disabled={!text.trim() || ask.isPending}
              >
                <ArrowUp />
              </button>
            )}
          </div>
        </form>
        {initial && (
          <div className="starters">
            {ideas.map(({ title, text, Icon, summary, comparison }) => (
              <button
                key={title}
                onClick={() => {
                  if (comparison && files.length < 2) {
                    setChoosing('compare')
                    return
                  }
                  if (summary) {
                    if (!files.length) {
                      setChoosing('summary')
                      return
                    }
                    setMode('summary')
                  } else if (mode === 'summary') setMode('semantic')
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
          <AttachmentPicker
            canUpload={me.role !== 'viewer'}
            files={picked}
            minimum={choosing === 'compare' ? 2 : choosing === 'summary' ? 1 : 0}
            select={(next) => {
              if (next.length !== picked.length || next.some((d, i) => d.id !== picked[i].id))
                selectDocs(next)
              if (choosing === 'compare') {
                if (mode === 'summary') setMode('semantic')
                setText(comparisonText)
              }
              if (choosing === 'summary') {
                setMode('summary')
                setText(summaryText)
              }
              setChoosing(null)
            }}
            close={() => setChoosing(null)}
          />
        )}
      </div>
    </section>
  )
}
export function HistoryPage() {
  const { rows, controls } = useList<Schema['HistoryItem']>('/chat/history')
  const [selected, setSelected] = useState<string>()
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
          {selected === h.id && (
            <>
              <Answer answer={h.response} />
              <Link className="link" to={'/chat/' + h.id}>
                Продолжить диалог <ArrowUpRight />
              </Link>
            </>
          )}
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
