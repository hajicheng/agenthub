import { imageType, isBitmap } from './image-compression'

export function clipboardFiles(data: DataTransfer) {
  const items = Array.from(data.items).flatMap(item => {
    const file = item.kind === 'file' && item.getAsFile()
    return file ? [file] : []
  })
  const now = Date.now()
  return (items.length ? items : Array.from(data.files)).map((file, index) => {
    if (!isBitmap(file) || (file.name && !/^image\.(png|jpe?g|webp|gif|avif|bmp|heic|heif)$/i.test(file.name))) return file
    const type = imageType(file)
    return new File([file], 'pasted-' + now + (index ? '-' + index : '') + '.' + type.slice(6), { type })
  })
}
