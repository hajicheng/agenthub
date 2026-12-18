import { useCallback, useEffect, useRef, useState, type RefObject } from 'react'
import { uploadAttachment } from '@/lib/api'
import { clipboardFiles } from '@/lib/clipboard-files'
import { isBitmap, MAX_IMAGES_PER_MESSAGE, prepareFile } from '@/lib/image-compression'
import { useAppStore } from '@/stores/app-store'

type Upload = { file: File; preview?: string; error?: string }

export function useComposerAttachmentIntake(conversationId: string, input: RefObject<HTMLTextAreaElement | null>,
  setError: (error: string | null) => void) {
  const jobs = useRef(new Map<string, Upload>())
  const [uploading, setUploading] = useState<Upload[]>([])
  const [dragging, setDragging] = useState<HTMLElement | null>(null)

  const remove = useCallback((job: Upload) => {
    for (const [key, value] of jobs.current) {
      if (value !== job) continue
      jobs.current.delete(key)
      if (job.preview) URL.revokeObjectURL(job.preview)
      setUploading([...jobs.current.values()])
      if (job.error) setError(null)
    }
  }, [setError])

  const intake = useCallback((files: FileList | File[] | null) => {
    if (!files?.length) return
    setError(null)
    for (const file of Array.from(files)) {
      const key = [file.name, file.size, file.lastModified].join(':')
      if (jobs.current.has(key)) continue
      const pending = useAppStore.getState().pendingAttachmentsByConv[conversationId] ?? []
      const count = pending.filter(a => a.kind === 'image').length + [...jobs.current.values()].filter(j => j.preview).length
      if (isBitmap(file) && count >= MAX_IMAGES_PER_MESSAGE) {
        setError('每条消息最多添加 5 张图片')
        continue
      }
      const job: Upload = { file, preview: isBitmap(file) ? URL.createObjectURL(file) : undefined }
      jobs.current.set(key, job)
      setUploading([...jobs.current.values()])
      void prepareFile(file).then(f => uploadAttachment(conversationId, f)).then(row => {
        if (jobs.current.get(key) !== job) return
        useAppStore.getState().addPendingAttachment(conversationId, row)
        remove(job)
      }).catch(error => {
        if (jobs.current.get(key) !== job) return
        const reason = file.name + ' 上传失败，' + String(error instanceof Error ? error.message : error)
        jobs.current.set(key, { ...job, error: reason })
        setError(reason)
        setUploading([...jobs.current.values()])
      })
    }
  }, [conversationId, remove, setError])

  useEffect(() => {
    const main = input.current?.closest('main')
    if (!main) return
    const active = jobs.current
    let depth = 0
    const valid = (e: DragEvent) => e.dataTransfer?.types.includes('Files') &&
      !e.dataTransfer.types.includes('application/x-agenthub-queue-item')
    const enter = (e: DragEvent) => {
      if (valid(e)) { e.preventDefault(); depth++; setDragging(main) }
    }
    const over = (e: DragEvent) => { if (valid(e)) e.preventDefault() }
    const leave = () => { if ((depth = Math.max(0, depth - 1)) === 0) setDragging(null) }
    const drop = (e: DragEvent) => {
      depth = 0
      setDragging(null)
      if (!valid(e)) return
      e.preventDefault()
      intake(e.dataTransfer!.files)
    }
    const paste = (e: ClipboardEvent) => {
      if (!e.clipboardData || (e.target !== input.current && e.target instanceof Element &&
        e.target.closest('textarea,input,[contenteditable=true]'))) return
      const files = clipboardFiles(e.clipboardData)
      if (!files.length) return
      if (!e.clipboardData.getData('text/plain')) e.preventDefault()
      intake(files)
    }
    main.addEventListener('paste', paste)
    main.addEventListener('dragenter', enter)
    main.addEventListener('dragover', over)
    main.addEventListener('dragleave', leave)
    main.addEventListener('drop', drop)
    return () => {
      main.removeEventListener('paste', paste)
      main.removeEventListener('dragenter', enter)
      main.removeEventListener('dragover', over)
      main.removeEventListener('dragleave', leave)
      main.removeEventListener('drop', drop)
      for (const job of active.values()) if (job.preview) URL.revokeObjectURL(job.preview)
      active.clear()
    }
  }, [input, intake])
  return { uploading, dragging, intake, remove }
}
