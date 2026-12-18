'use client'

import { AttachmentChip, PendingAttachmentChip } from '@/components/attachment-chip'
import type { AttachmentRow } from '@/db/schema'

export interface UploadingAttachment {
  file: File
  preview?: string
  error?: string
}

/** 待发送图片缩略图条与文件芯片条（含本地预览、上传中态与失败重试） */
export function ComposerAttachmentStrip({
  pending,
  uploading,
  onRemovePending,
  onCancelUploading,
  onRetryUploading,
}: {
  pending: AttachmentRow[]
  uploading: UploadingAttachment[]
  onRemovePending: (id: string) => void
  onCancelUploading: (job: UploadingAttachment) => void
  onRetryUploading: (job: UploadingAttachment) => void
}) {
  if (pending.length === 0 && uploading.length === 0) return null

  return (
    <div className="flex flex-wrap gap-2 px-3 pt-2.5">
      {pending.map((a) => (
        <AttachmentChip
          key={a.id}
          attachment={{
            id: a.id,
            fileName: a.fileName,
            size: a.size,
            mimeType: a.mimeType,
            kind: a.kind,
          }}
          context="compose"
          onRemove={() => onRemovePending(a.id)}
        />
      ))}
      {uploading.map((u) => (
        <PendingAttachmentChip
          key={[u.file.name, u.file.size, u.file.lastModified].join(':')}
          fileName={u.file.name}
          preview={u.preview}
          error={u.error}
          onCancel={() => onCancelUploading(u)}
          retry={() => onRetryUploading(u)}
        />
      ))}
    </div>
  )
}
