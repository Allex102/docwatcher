import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { ChevronLeft, ChevronRight, Download, ZoomIn, ZoomOut } from 'lucide-react'
import type { PDFDocumentProxy } from 'pdfjs-dist'
import { download, original, type Original } from './api'
import { Feedback } from './ui'

function Pdf({ file, start }: { file: Blob; start: number }) {
  const canvas = useRef<HTMLCanvasElement>(null)
  const [doc, setDoc] = useState<PDFDocumentProxy>()
  const [page, setPage] = useState(start)
  const [zoom, setZoom] = useState(1)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    let stopped = false
    let task: ReturnType<typeof import('pdfjs-dist').getDocument> | undefined
    async function load() {
      const [pdf, worker, data] = await Promise.all([
        import('pdfjs-dist'),
        import('pdfjs-dist/build/pdf.worker.min.mjs?url'),
        file.arrayBuffer(),
      ])
      if (stopped) return
      pdf.GlobalWorkerOptions.workerSrc = worker.default
      task = pdf.getDocument({ data })
      const loaded = await task.promise
      if (!stopped) setDoc(loaded)
    }
    load().catch(() => {
      if (!stopped) setFailed(true)
    })
    return () => {
      stopped = true
      void task?.destroy()
    }
  }, [file])
  useEffect(() => {
    if (!doc) return
    let stopped = false
    let cancel = () => {}
    doc
      .getPage(page)
      .then(async (p) => {
        const node = canvas.current
        if (stopped || !node) return
        const bounds = p.getViewport({ scale: 1 })
        const scale = Math.min(2, 2400 / Math.max(bounds.width, bounds.height))
        const viewport = p.getViewport({ scale })
        node.width = viewport.width
        node.height = viewport.height
        const render = p.render({ canvas: node, viewport })
        cancel = () => render.cancel()
        await render.promise
      })
      .catch(() => {
        if (!stopped) setFailed(true)
      })
    return () => {
      stopped = true
      cancel()
    }
  }, [doc, page])
  if (failed)
    return <p role="alert">Не удалось отобразить страницу. Скачайте оригинал для просмотра.</p>
  if (!doc) return <Feedback busy />
  return (
    <>
      <div className="row tools">
        <button title="Предыдущая страница" disabled={page <= 1} onClick={() => setPage(page - 1)}>
          <ChevronLeft />
        </button>
        {page} / {doc.numPages}
        <button
          title="Следующая страница"
          disabled={page >= doc.numPages}
          onClick={() => setPage(page + 1)}
        >
          <ChevronRight />
        </button>
        <button title="Уменьшить" disabled={zoom <= 0.5} onClick={() => setZoom(zoom - 0.25)}>
          <ZoomOut />
        </button>
        {zoom * 100}%
        <button title="Увеличить" disabled={zoom >= 3} onClick={() => setZoom(zoom + 0.25)}>
          <ZoomIn />
        </button>
      </div>
      <div className="canvas">
        <canvas aria-label={'Страница ' + page} ref={canvas} style={{ width: zoom * 100 + '%' }} />
      </div>
    </>
  )
}
export function Reader({ source, start = 1 }: { source: Original; start?: number }) {
  const format = source.filename.split('.').pop()?.toLowerCase()
  const file = useQuery({
    queryKey: ['original', source.document_id, source.version],
    queryFn: async ({ signal }) => {
      const blob = await original(source, signal)
      return format === 'txt' ? blob.text() : blob
    },
    enabled: format === 'txt' || format === 'pdf',
    gcTime: 0,
    refetchOnWindowFocus: false,
  })
  const save = useMutation({ mutationFn: () => download(source) })
  return (
    <div className="reader">
      <div className="bar">
        <small>Версия {source.version}</small>
        <button disabled={save.isPending} onClick={() => save.mutate()}>
          <Download />
          Скачать
        </button>
      </div>
      <Feedback busy={file.isLoading} error={file.error ?? save.error} />
      {file.data instanceof Blob && <Pdf file={file.data} start={start} />}
      {typeof file.data === 'string' && <pre>{file.data}</pre>}
      {format === 'docx' && <p>Для просмотра DOCX скачайте оригинал.</p>}
    </div>
  )
}
