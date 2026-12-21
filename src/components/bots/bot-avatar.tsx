import { Check, Pencil, Upload } from 'lucide-react'
import { useRef, useState } from 'react'

import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { cn } from '@/lib/utils'

const faces = {
  penguin: ['企鹅', '#b9e2fa', '#223c59'],
  fox: ['狐狸', '#ffe0b4', '#e5793d'],
  owl: ['猫头鹰', '#d8ceff', '#7564b0'],
  cat: ['小猫', '#ffd5dd', '#ad6271'],
  rabbit: ['兔子', '#caefdd', '#fffaf0'],
  bear: ['小熊', '#ffdfa8', '#b2764b'],
}

export function BotAvatar({ avatar = 'penguin', className }: { avatar?: string; className?: string }) {
  const style = cn('inline-block shrink-0 overflow-hidden rounded-2xl', className)
  if (/^data:image\/jpeg;base64,[a-zA-Z0-9+/=]+$/.test(avatar)) {
    return <span role="img" aria-label="自定义头像" className={cn(style, 'bg-cover')} style={{ backgroundImage: `url(${avatar})` }} />
  }
  const [label, backdrop, fur] = faces[avatar as keyof typeof faces] ?? faces.penguin
  const pointed = ['fox', 'cat', 'owl'].includes(avatar)
  const bird = avatar === 'penguin' || avatar === 'owl'
  return (
    <svg role="img" aria-label={label} viewBox="0 0 80 80" className={style}>
      <rect width="80" height="80" fill={backdrop} />
      <g stroke="#1b2a40" strokeWidth="1.8" strokeLinejoin="round" fill={fur}>
        {pointed && <path d="M13 37 10 10Q10 7 14 9L34 22H46L66 9Q70 7 70 10L67 37Z" />}
        {avatar === 'bear' && <><circle cx="17" cy="23" r="11" /><circle cx="63" cy="23" r="11" /></>}
        {avatar === 'rabbit' && <><ellipse cx="26" cy="24" rx="8" ry="21" /><ellipse cx="54" cy="24" rx="8" ry="21" /></>}
        <path d="M10 84V49Q10 17 40 17T70 49V84Z" />
        <path fill="#fff9e9" stroke="none" d="M17 81V49C17 32 32 31 40 39C48 31 63 32 63 49V81Z" />
        <path d="M4 75Q6 59 17 63Q25 67 16 80M76 75Q74 59 63 63Q55 67 64 80" />
      </g>
      {[29, 51].map((x) => <g key={x}>
        {avatar === 'owl' && <circle cx={x} cy="47" r="10" fill="white" stroke="#342551" strokeWidth="2" />}
        <ellipse cx={x} cy="47" rx="3.3" ry="4.6" fill="#1b2a40" />
        <circle cx={x + 1} cy="45" r="1.1" fill="white" />
        <ellipse cx={x < 40 ? 24 : 56} cy="54" rx="4" ry="2" fill="#ffa6a0" opacity=".72" />
      </g>)}
      {bird ? <path d="M35 52Q40 48 45 52L40 57Z" fill="#ffb33f" stroke="#75431b" /> :
        <path d="M37 51H43L40 54ZM40 54Q36 60 33 55M40 54Q44 60 47 55" stroke="#1b2a40" fill="#1b2a40" />}
    </svg>
  )
}

async function thumbnail(file: File) {
  if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type) || file.size > 5 * 1024 * 1024) {
    throw new Error('请选择 5 MB 以内的 JPG、PNG 或 WebP 图片')
  }
  const bitmap = await createImageBitmap(file)
  try {
    const size = Math.min(bitmap.width, bitmap.height)
    const canvas = document.createElement('canvas')
    canvas.width = canvas.height = 160
    const ctx = canvas.getContext('2d')
    if (!ctx) throw new Error('无法处理图片')
    ctx.fillStyle = '#fff'
    ctx.fillRect(0, 0, 160, 160)
    ctx.drawImage(bitmap, (bitmap.width - size) / 2, (bitmap.height - size) / 2, size, size, 0, 0, 160, 160)
    return canvas.toDataURL('image/jpeg', 0.82)
  } finally {
    bitmap.close()
  }
}

export function AvatarPicker({ value, onChange, onError, onBusy }: {
  value: string; onChange: (value: string) => void; onError: (message: string) => void; onBusy: (busy: boolean) => void
}) {
  const [open, setOpen] = useState(false)
  const input = useRef<HTMLInputElement>(null)
  return <>
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger aria-label="更换头像" className="relative rounded-[22px] ring-[3px] ring-background shadow-sm">
        <BotAvatar avatar={value} className="block size-[72px] rounded-[21px]" />
        <span className="absolute -right-1 -bottom-1 grid size-6 place-items-center rounded-full border bg-popover shadow-sm"><Pencil className="size-3" /></span>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-48">
        <div className="grid grid-cols-3 gap-2">
          {Object.entries(faces).map(([id, [name]]) => <button key={id} type="button" aria-label={name}
            className="relative rounded-xl hover:ring-2 hover:ring-primary/50" onClick={() => { onChange(id); setOpen(false) }}>
            <BotAvatar avatar={id} className="block w-full rounded-xl" />
            {id === value && <Check className="absolute -right-1 -bottom-1 size-4 rounded-full bg-primary p-0.5 text-primary-foreground" />}
          </button>)}
        </div>
        <button type="button" className="flex items-center justify-center gap-2 rounded-md py-1.5 text-xs hover:bg-muted"
          onClick={() => { setOpen(false); input.current?.click() }}><Upload className="size-3.5" /> 上传图片</button>
      </PopoverContent>
    </Popover>
    <input hidden type="file" ref={input} accept="image/png,image/jpeg,image/webp" onChange={async (e) => {
      const file = e.target.files?.[0]
      e.target.value = ''
      if (!file) return
      onBusy(true)
      onError('')
      try { onChange(await thumbnail(file)) }
      catch (error) { onError(error instanceof Error ? error.message : '无法读取图片') }
      finally { onBusy(false) }
    }} />
  </>
}
