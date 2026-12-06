'use client'

import { Search } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { useSearchStore } from '@/stores/search-store'

export function GlobalSearchTrigger() {
  const openSearch = useSearchStore((s) => s.openSearch)

  return (
    <Button
      type="button"
      variant="ghost"
      size="icon-sm"
      onClick={openSearch}
      title="搜索消息内容 (⌘K)"
      aria-label="搜索消息内容"
      className="no-drag shrink-0 text-muted-foreground hover:bg-sidebar-accent hover:text-sidebar-foreground"
    >
      <Search className="size-4" />
    </Button>
  )
}
