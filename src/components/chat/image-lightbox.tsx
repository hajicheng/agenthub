'use client'

import { useEffect, useRef, useState } from 'react'
import { ChevronLeft, ChevronRight, Copy, Download, X, ZoomIn, ZoomOut } from 'lucide-react'
import { attachmentDownloadUrl } from '@/lib/api'

export type GalleryImage = { id: string; fileName: string }

export function ImageGallery({ images, compact = false }: { images: GalleryImage[]; compact?: boolean }) {
  const [index, setIndex] = useState<number | null>(null)
  const single = images.length === 1
  return (
    <div className={compact ? 'size-full' : single ? 'max-w-sm' :
      'grid w-[min(24rem,100%)] gap-1 overflow-hidden rounded-2xl ' +
        (images.length === 3 ? 'grid-cols-[3fr_2fr]' : 'grid-cols-2')}>
      {images.slice(0, 4).map((item, i) => (
        <button type="button" key={item.id} title={item.fileName} onClick={() => setIndex(i)}
          className={'relative block max-w-full overflow-hidden ring-1 ring-black/8 ring-inset dark:ring-white/10 ' +
            (compact ? 'size-full' : single ? 'rounded-2xl' : images.length === 3 && !i ? 'row-span-2' : 'h-32')}>
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img alt={item.fileName} src={attachmentDownloadUrl(item.id)}
            className={!compact && single ? 'max-h-64 max-w-full object-contain' : 'absolute inset-0 size-full object-cover'} />
          {i === 3 && images.length > 4 && <span className="absolute inset-0 grid place-items-center bg-black/50 text-xl text-white">+{images.length - 4}</span>}
        </button>
      ))}
      {index !== null && images[index] && <Lightbox images={images} initial={index} close={() => setIndex(null)} />}
    </div>
  )
}

function Lightbox({ images, initial, close }: { images: GalleryImage[]; initial: number; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const viewport = useRef<HTMLDivElement>(null)
  const image = useRef<HTMLImageElement>(null)
  const [index, setIndex] = useState(initial)
  const [width, setWidth] = useState<number | 'auto' | null>(null)
  const [feedback, setFeedback] = useState('')
  const item = images[index] ?? images[0]
  const url = attachmentDownloadUrl(item.id)
  useEffect(() => { dialog.current?.showModal() }, [])
  useEffect(() => {
    if (!feedback) return
    const timer = setTimeout(() => setFeedback(''), 1800)
    return () => clearTimeout(timer)
  }, [feedback])
  useEffect(() => {
    const area = viewport.current
    if (!area) return
    function wheel(event: WheelEvent) {
      if (!(event.ctrlKey || event.metaKey) || !event.deltaY) return
      event.preventDefault()
      zoom(event.deltaY > 0 ? 0.9 : 1.1)
    }
    area.addEventListener('wheel', wheel, { passive: false })
    return () => area.removeEventListener('wheel', wheel)
  }, [])
  function move(delta: number) {
    setIndex((index + delta + images.length) % images.length)
    setWidth(null)
    viewport.current?.scrollTo(0, 0)
    setFeedback('')
  }
  function zoom(factor: number) {
    const el = image.current
    if (!el?.complete || !el.naturalWidth) return
    const native = el.naturalWidth
    const current = el.width
    setWidth(previous => Math.max(1, native * 0.05,
      Math.min(native * 6, factor * (typeof previous === 'number' ? previous : current))))
  }
  async function copy() {
    try {
      const el = image.current!
      const canvas = document.createElement('canvas')
      canvas.width = el.naturalWidth
      canvas.height = el.naturalHeight
      canvas.getContext('2d')!.drawImage(el, 0, 0)
      const png = new Promise<Blob>((resolve, reject) => canvas.toBlob(blob => blob ? resolve(blob) : reject()))
      await navigator.clipboard.write([new ClipboardItem({ 'image/png': png })])
      setFeedback('已复制')
    } catch { setFeedback('复制失败，请下载') }
  }
  return (
    <dialog ref={dialog} aria-label="图片预览" onClose={close} onKeyDown={e => {
      if (e.key === 'ArrowLeft') move(-1)
      if (e.key === 'ArrowRight') move(1)
    }} className="fixed inset-0 m-0 h-dvh max-h-none w-screen max-w-none bg-black/90 text-white backdrop:bg-transparent">
      <div className="flex h-full flex-col">
        <div className="flex flex-wrap items-center justify-center gap-3 p-4 text-sm [&_svg]:size-5">
          <span>{index + 1} / {images.length}</span>
          <button title="缩小" onClick={() => zoom(0.8)}><ZoomOut /></button>
          <button onClick={() => setWidth('auto')}>100%</button>
          <button title="放大" onClick={() => zoom(1.25)}><ZoomIn /></button>
          <button onClick={() => setWidth(null)}>适应屏幕</button>
          <a title="下载原图" href={url} download={item.fileName}><Download /></a>
          <button title="复制图片" onClick={copy}><Copy /></button>
          <span role="status">{feedback}</span>
          <button title="关闭" onClick={close}><X /></button>
        </div>
        <div ref={viewport} className="flex min-h-0 flex-1 overflow-auto overscroll-contain"
          onClick={e => { if (e.target === e.currentTarget) close() }}>
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img key={item.id} ref={image} src={url} alt={item.fileName} className="m-auto shrink-0 object-contain"
            style={width === null ? { maxHeight: '100%' } : { maxWidth: 'none', width }} />
        </div>
        {images.length > 1 && <>
          <button className="absolute top-1/2 left-2 rounded-full bg-black/60 p-2" title="上一张" onClick={() => move(-1)}><ChevronLeft /></button>
          <button className="absolute top-1/2 right-2 rounded-full bg-black/60 p-2" title="下一张" onClick={() => move(1)}><ChevronRight /></button>
        </>}
      </div>
    </dialog>
  )
}
