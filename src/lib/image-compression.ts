export const MAX_IMAGE_EDGE = 2048
export const TARGET_MAX_IMAGE_BYTES = 3.5 * 1024 * 1024
export const MAX_IMAGES_PER_MESSAGE = 5

export function imageType(file: Pick<File, 'name' | 'type'>) {
  const ext = file.name.split('.').pop()?.toLowerCase()
  if (ext === 'svg') return 'image/svg+xml'
  if (file.type === 'image/jpg') return 'image/jpeg'
  if (file.type === 'image/x-ms-bmp') return 'image/bmp'
  if (file.type && file.type !== 'application/octet-stream') return file.type
  return ext && /^(png|jpe?g|webp|gif|avif|bmp|heic|heif)$/.test(ext)
    ? 'image/' + (ext === 'jpg' ? 'jpeg' : ext) : file.type
}

export function isBitmap(file: File) {
  return /^image\/(png|jpeg|webp|gif|avif|bmp|heic|heif)$/.test(imageType(file))
}

export function scaledSize(width: number, height: number) {
  const ratio = Math.min(1, MAX_IMAGE_EDGE / Math.max(width, height))
  return [width, height].map(n => Math.max(1, Math.round(n * ratio)))
}

export async function prepareFile(file: File) {
  const type = imageType(file)
  if (type !== file.type) file = new File([file], file.name, { type, lastModified: file.lastModified })
  if (!isBitmap(file)) return file
  if (type === 'image/gif') {
    if (file.size > 5 * 1024 * 1024) throw new Error('GIF 不能超过 5 MB')
    return file
  }
  const heic = /hei[cf]/.test(type)
  let bitmap: ImageBitmap
  try {
    bitmap = await createImageBitmap(file)
  } catch {
    throw new Error(heic ? '当前浏览器不支持 HEIC 解码，请转为 PNG/JPG 后上传' : '图片解码失败，请检查文件格式')
  }
  try {
    const [width, height] = scaledSize(bitmap.width, bitmap.height)
    if (width === bitmap.width && height === bitmap.height && file.size <= TARGET_MAX_IMAGE_BYTES &&
        ['image/jpeg', 'image/png', 'image/webp'].includes(type)) return file
    const canvas = document.createElement('canvas')
    canvas.width = width
    canvas.height = height
    const ctx = canvas.getContext('2d')
    if (!ctx) throw new Error('无法创建图片画布')
    ctx.drawImage(bitmap, 0, 0, width, height)
    for (const quality of [1, 0.90, 0.82, 0.72]) {
      if (quality === 1 && (heic || type === 'image/jpeg')) continue
      const mime = quality === 1 ? 'image/png' : heic || type === 'image/jpeg' ? 'image/jpeg' : 'image/webp'
      const blob = await new Promise<Blob | null>(resolve => canvas.toBlob(resolve, mime, quality))
      if (blob && blob.size <= TARGET_MAX_IMAGE_BYTES) {
        return new File([blob], file.name.replace(/\.[^.]+$/, '') + '.' + blob.type.slice(6), { type: blob.type })
      }
    }
    throw new Error('压缩后图片仍超过 3.5 MB，请缩小图片')
  } finally {
    bitmap.close()
  }
}
