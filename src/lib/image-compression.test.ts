import { expect, test } from 'vitest'
import { imageType, isBitmap, scaledSize, prepareFile } from './image-compression'

test('infers missing bitmap MIME and leaves vector files out of vision', () => {
  expect(imageType(new File([], 'A.JPG'))).toBe('image/jpeg')
  expect(imageType(new File([], 'A.heic', { type: 'application/octet-stream' }))).toBe('image/heic')
  expect(isBitmap(new File([], 'A.SVG', { type: 'image/png' }))).toBe(false)
  expect(scaledSize(2048, 4096)).toEqual([1024, 2048])
  expect(scaledSize(400, 300)).toEqual([400, 300])
})

test('preserves GIF bytes and reports unsupported HEIC decoding', async () => {
  const gif = new File(['gif'], 'small.gif', { type: 'image/gif' })
  expect(await prepareFile(gif)).toBe(gif)
  await expect(prepareFile(new File(['bad'], 'a.heif'))).rejects.toThrow('HEIC')
})
