import { MainWorkspace } from '@/components/main-workspace'
import { MessageHighlightLayer } from '@/components/message-highlight-layer'
import { SelectionPopover } from '@/components/selection-popover'
import { Sidebar } from '@/components/sidebar'

export default function Home() {
  return (
    <div className="flex h-screen overflow-hidden bg-background">
      <Sidebar />
      <MainWorkspace />
      <SelectionPopover />
      <MessageHighlightLayer />
    </div>
  )
}
