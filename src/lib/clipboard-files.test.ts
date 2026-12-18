import { expect, test } from 'vitest'
import { clipboardFiles } from './clipboard-files'

test('normalizes generic clipboard names and MIME aliases', () => {
  const files = [new File([], 'image.jpeg', { type: 'image/jpg' }), new File([], 'image.webp'),
    new File([], '', { type: 'image/x-ms-bmp' })]
  const result = clipboardFiles({ items: [], files } as unknown as DataTransfer)
  expect(result.map(f => f.name.replace(/^pasted-\d+(-\d+)?/, ''))).toEqual(['.jpeg', '.webp', '.bmp'])
  expect(result[0].type).toBe('image/jpeg')
})

test('prefers clipboard items, gives screenshots distinct names and preserves files', () => {
  const image = new File(['png'], 'image.png', { type: 'image/png' })
  const doc = new File(['txt'], 'note.txt')
  const data = {
    items: [image, image, doc].map(file => ({ kind: 'file', getAsFile: () => file })),
    files: [doc],
  } as unknown as DataTransfer
  const files = clipboardFiles(data)
  expect(files).toHaveLength(3)
  expect(files[0].name).toMatch(/^pasted-\d+\.png$/)
  expect(files[1].name).toMatch(/-1\.png$/)
  expect(files[2]).toBe(doc)
  expect(clipboardFiles({ items: [], files: [doc] } as unknown as DataTransfer)).toEqual([doc])
})
