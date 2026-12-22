'use client'

import {
  ReactFlow,
  ReactFlowProvider,
  SelectionMode,
  useReactFlow,
  type EdgeTypes,
  type NodeTypes,
  type Viewport,
} from '@xyflow/react'
import { Download, RotateCcw, Star, Workflow } from 'lucide-react'
import dynamic from 'next/dynamic'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { fetchConversations } from '@/lib/api'
import { useAppStore } from '@/stores/app-store'
import { cn } from '@/lib/utils'
import {
  DEFAULT_WORKFLOW_VIEWPORT,
  deleteWorkflowViewportCache,
  readWorkflowViewportCache,
  WORKFLOW_FIT_MAX_ZOOM,
  WORKFLOW_MAX_ZOOM,
  WORKFLOW_MIN_ZOOM,
  writeWorkflowViewportCache,
} from '@/lib/workflow-viewport-cache'
import { useWorkflowStore } from '@/stores/workflow-store'

import { DotMatrixCanvas } from './dot-matrix-canvas'
import { WorkflowConnectionLine } from './workflow-connection-line'
import { ExternalAgentChoices, WorkflowContextMenu, type CanvasContextMenuState } from './workflow-context-menu'
import { WorkflowBotPicker } from './workflow-bot-picker'
import { WorkflowControls } from './workflow-controls'
import { WorkflowEdgeComponent } from './workflow-edge'
import { WorkflowLibraryPopover } from './workflow-library-popover'
import { WorkflowNodeComponent } from './workflow-node'
import { WorkflowNodeEditDock } from './workflow-node-edit-dock'
import { WorkflowNodeInspector } from './workflow-node-inspector'
import './workflow-canvas.css'

const SettingsDialog = dynamic(() => import('@/components/settings-dialog').then((m) => m.SettingsDialog),
  { ssr: false })

const SNAP_GRID: [number, number] = [26, 26]
const PRO_OPTIONS = { hideAttribution: true }

const NODE_TYPES: NodeTypes = {
  workflowNode: WorkflowNodeComponent,
}

const EDGE_TYPES: EdgeTypes = {
  workflowEdge: WorkflowEdgeComponent,
}

function WorkflowEditorInner() {
  const { fitView, getNodes, getViewport, screenToFlowPosition, setViewport } = useReactFlow()
  const containerRef = useRef<HTMLDivElement>(null)

  const workflows = useWorkflowStore((s) => s.workflows)
  const activeWorkflowId = useWorkflowStore((s) => s.activeWorkflowId)
  const hydrate = useWorkflowStore((s) => s.hydrate)
  const hydrated = useWorkflowStore((s) => s.hydrated)
  const connectWorkflow = useWorkflowStore((s) => s.connectWorkflow)
  const setActiveWorkflow = useWorkflowStore((s) => s.setActiveWorkflow)
  const createWorkflow = useWorkflowStore((s) => s.createWorkflow)
  const duplicateWorkflow = useWorkflowStore((s) => s.duplicateWorkflow)
  const deleteWorkflow = useWorkflowStore((s) => s.deleteWorkflow)
  const importWorkflow = useWorkflowStore((s) => s.importWorkflowJson)
  const syncError = useWorkflowStore((s) => s.syncError)
  const syncConflict = useWorkflowStore((s) => s.syncConflict)
  const resolveConflict = useWorkflowStore((s) => s.resolveConflict)
  const onNodesChange = useWorkflowStore((s) => s.onNodesChange)
  const onEdgesChange = useWorkflowStore((s) => s.onEdgesChange)
  const onConnect = useWorkflowStore((s) => s.onConnect)
  const pushHistory = useWorkflowStore((s) => s.pushHistory)
  const undo = useWorkflowStore((s) => s.undo)
  const redo = useWorkflowStore((s) => s.redo)
  const tool = useWorkflowStore((s) => s.tool)
  const setTool = useWorkflowStore((s) => s.setTool)
  const snapEnabled = useWorkflowStore((s) => s.snapEnabled)
  const setSelectedNodeId = useWorkflowStore((s) => s.setSelectedNodeId)
  const selectedNodeId = useWorkflowStore((s) => s.selectedNodeId)
  const inspectorOpen = useWorkflowStore((s) => s.inspectorOpen)
  const setInspectorOpen = useWorkflowStore((s) => s.setInspectorOpen)
  const defaultWorkflowId = useWorkflowStore((s) => s.defaultWorkflowId)
  const changeDefault = useWorkflowStore((s) => s.changeDefaultWorkflow)
  const conversationId = useWorkflowStore((s) => s.conversationContextId)
  const addExternalAgent = useWorkflowStore((s) => s.addExternalAgent)
  const refreshCatalog = useWorkflowStore((s) => s.refreshProviderCatalog)
  const renameWorkflow = useWorkflowStore((s) => s.renameWorkflow)
  const resetActiveWorkflowToTemplate = useWorkflowStore((s) => s.resetActiveWorkflowToTemplate)
  const exportActiveWorkflowJson = useWorkflowStore((s) => s.exportActiveWorkflowJson)

  const [spacePressed, setSpacePressed] = useState(false)
  const [contextMenu, setContextMenu] = useState<CanvasContextMenuState | null>(null)
  const [editingName, setEditingName] = useState(false)
  const [draftName, setDraftName] = useState('')
  const [libraryError, setLibraryError] = useState('')
  const [libraryBusy, setLibraryBusy] = useState(false)
  const [providerSettings, setProviderSettings] = useState(false)
  const closeContextMenu = useCallback(() => setContextMenu(null), [])

  useEffect(() => {
    hydrate()
  }, [hydrate])

  useEffect(() => {
    if (hydrated) return connectWorkflow(activeWorkflowId)
  }, [activeWorkflowId, connectWorkflow, hydrated])

  const activeWorkflow = workflows[activeWorkflowId]
  const nodes = useMemo(() => activeWorkflow?.nodes ?? [], [activeWorkflow])
  const edges = useMemo(() => activeWorkflow?.edges ?? [], [activeWorkflow])

  const selected = nodes.find((node) => node.id === selectedNodeId)
  const showDock = selected?.data.kind === 'agent' && nodes.filter((node) => node.selected).length === 1
  const dragging = nodes.some((node) => node.dragging)
  const isDefault = defaultWorkflowId === activeWorkflowId
  const isHandMode = tool === 'hand' || spacePressed

  const [flowInitialized, setFlowInitialized] = useState(false)
  const [viewportReady, setViewportReady] = useState(false)
  const [defaultViewport] = useState<Viewport>(() =>
    (hydrated && typeof window !== 'undefined'
      ? readWorkflowViewportCache(window.localStorage, activeWorkflowId)
      : null) ?? DEFAULT_WORKFLOW_VIEWPORT,
  )
  const viewportReadyRef = useRef(false)
  const appliedWorkflowRef = useRef<string | null>(null)
  const latestViewportRef = useRef<{ workflowId: string; viewport: Viewport } | null>(null)
  const saveViewportTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  const persistViewportNow = useCallback((workflowId: string, viewport: Viewport) => {
    if (saveViewportTimerRef.current !== null) {
      clearTimeout(saveViewportTimerRef.current)
      saveViewportTimerRef.current = null
    }
    if (typeof window !== 'undefined') {
      writeWorkflowViewportCache(window.localStorage, workflowId, viewport)
    }
  }, [])

  const handleViewportChange = useCallback((nextViewport: Viewport) => {
    if (!viewportReadyRef.current || appliedWorkflowRef.current !== activeWorkflowId) return
    latestViewportRef.current = { workflowId: activeWorkflowId, viewport: nextViewport }
    if (saveViewportTimerRef.current !== null) return
    saveViewportTimerRef.current = setTimeout(() => {
      saveViewportTimerRef.current = null
      const latest = latestViewportRef.current
      if (latest && typeof window !== 'undefined') {
        writeWorkflowViewportCache(window.localStorage, latest.workflowId, latest.viewport)
      }
    }, 300)
  }, [activeWorkflowId])

  const handleMoveEnd = useCallback((_: unknown, nextViewport: Viewport) => {
    if (!viewportReadyRef.current || appliedWorkflowRef.current !== activeWorkflowId) return
    latestViewportRef.current = { workflowId: activeWorkflowId, viewport: nextViewport }
    persistViewportNow(activeWorkflowId, nextViewport)
  }, [activeWorkflowId, persistViewportNow])

  useEffect(() => () => {
    if (saveViewportTimerRef.current !== null) {
      clearTimeout(saveViewportTimerRef.current)
      saveViewportTimerRef.current = null
    }
    if (viewportReadyRef.current && latestViewportRef.current && typeof window !== 'undefined') {
      writeWorkflowViewportCache(
        window.localStorage,
        latestViewportRef.current.workflowId,
        latestViewportRef.current.viewport,
      )
    }
  }, [])

  // 优先恢复当前工作流缓存视口；首次打开无缓存时按 maxZoom=1 居中适配，避免少量节点被过度放大
  const nodeIdsKey = useMemo(() => nodes.map((n) => n.id).join('\0'), [nodes])
  useEffect(() => {
    if (!hydrated || !flowInitialized) return
    if (appliedWorkflowRef.current === activeWorkflowId) return

    const expectedIds = nodeIdsKey ? nodeIdsKey.split('\0') : []
    const isSwitch = appliedWorkflowRef.current !== null
    if (isSwitch && latestViewportRef.current && latestViewportRef.current.workflowId !== activeWorkflowId) {
      persistViewportNow(latestViewportRef.current.workflowId, latestViewportRef.current.viewport)
    }

    let cancelled = false
    const cached = typeof window !== 'undefined'
      ? readWorkflowViewportCache(window.localStorage, activeWorkflowId)
      : null

    if (cached || expectedIds.length === 0) {
      const target = cached ?? DEFAULT_WORKFLOW_VIEWPORT
      appliedWorkflowRef.current = activeWorkflowId
      latestViewportRef.current = { workflowId: activeWorkflowId, viewport: target }
      void setViewport(target, { duration: 0 }).finally(() => {
        if (cancelled) return
        viewportReadyRef.current = true
        setViewportReady(true)
      })
      return () => { cancelled = true }
    }

    const expectedIdSet = new Set(expectedIds)
    let attempts = 0
    let rafId = 0
    const tryFit = () => {
      if (cancelled) return
      const currentNodes = getNodes()
      const allMeasured =
        currentNodes.length === expectedIdSet.size &&
        currentNodes.every((n) => expectedIdSet.has(n.id) && (n.measured?.width ?? 0) > 0 && (n.measured?.height ?? 0) > 0)
      if (!allMeasured && attempts < 12) {
        attempts += 1
        rafId = window.requestAnimationFrame(tryFit)
        return
      }
      appliedWorkflowRef.current = activeWorkflowId
      void fitView({
        padding: 0.22,
        maxZoom: WORKFLOW_FIT_MAX_ZOOM,
        duration: isSwitch ? 220 : 0,
      }).finally(() => {
        if (cancelled) return
        const fitted = getViewport()
        latestViewportRef.current = { workflowId: activeWorkflowId, viewport: fitted }
        viewportReadyRef.current = true
        setViewportReady(true)
        persistViewportNow(activeWorkflowId, fitted)
      })
    }

    rafId = window.requestAnimationFrame(tryFit)
    return () => {
      cancelled = true
      window.cancelAnimationFrame(rafId)
    }
  }, [activeWorkflowId, fitView, flowInitialized, getNodes, getViewport, hydrated, nodeIdsKey, persistViewportNow, setViewport])

  // 全局画布快捷键（输入框聚焦时跳过）
  useEffect(() => {
    const isEditable = (target: EventTarget | null) => {
      if (!(target instanceof HTMLElement)) return false
      const tag = target.tagName
      return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable
    }

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented) return
      if (e.key === 'Escape') {
        if (e.target instanceof Element && e.target.closest(
          '[role="dialog"],[data-slot="popover-content"],[data-slot="popover-trigger"][aria-expanded="true"]',
        )) return
        closeContextMenu()
        setSelectedNodeId(null)
        return
      }
      if (isEditable(e.target) || (e.target instanceof HTMLElement && e.target.closest('button,[role="dialog"],summary'))) return

      if (e.code === 'Space' && !e.repeat) {
        e.preventDefault()
        setSpacePressed(true)
        return
      }

      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'z') {
        e.preventDefault()
        if (e.shiftKey) {
          redo()
        } else {
          undo()
        }
        return
      }

      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'y') {
        e.preventDefault()
        redo()
        return
      }

      if (!e.metaKey && !e.ctrlKey && !e.altKey) {
        const key = e.key.toLowerCase()
        if (key === 'v') setTool('move')
        if (key === 'h') setTool('hand')
      }
    }

    const handleKeyUp = (e: KeyboardEvent) => {
      if (e.code === 'Space') {
        setSpacePressed(false)
      }
    }

    const handleBlur = () => setSpacePressed(false)

    window.addEventListener('keydown', handleKeyDown)
    window.addEventListener('keyup', handleKeyUp)
    window.addEventListener('blur', handleBlur)
    return () => {
      window.removeEventListener('keydown', handleKeyDown)
      window.removeEventListener('keyup', handleKeyUp)
      window.removeEventListener('blur', handleBlur)
    }
  }, [closeContextMenu, redo, setSelectedNodeId, setTool, undo])

  const handlePaneContextMenu = useCallback((event: MouseEvent | React.MouseEvent) => {
    event.preventDefault()
    const rect = containerRef.current?.getBoundingClientRect()
    if (!rect) return
    setContextMenu({
      clientX: event.clientX,
      clientY: event.clientY,
      localX: Math.max(6, Math.min(event.clientX - rect.left, rect.width - 246)),
      localY: Math.max(6, Math.min(event.clientY - rect.top, rect.height - 6)),
      height: rect.height,
    })
  }, [])

  async function libraryAction(action: 'default' | 'duplicate' | 'conversationCopy', targetId = activeWorkflowId) {
    setLibraryBusy(true)
    setLibraryError('')
    try {
      if (action === 'default') await changeDefault(isDefault ? null : activeWorkflowId)
      else {
        await duplicateWorkflow(targetId, action === 'conversationCopy' ? conversationId ?? undefined : undefined)
        if (action === 'conversationCopy') useAppStore.getState().setConversations(await fetchConversations())
      }
    } catch (error) {
      setLibraryError(error instanceof Error ? error.message : String(error))
    } finally {
      setLibraryBusy(false)
    }
  }

  const handleExport = () => {
    const json = exportActiveWorkflowJson()
    const blob = new Blob([json], { type: 'application/json;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `${(activeWorkflow?.name || 'workflow').replace(/[\\/:*?"<>|]/g, '_')}.json`
    link.click()
    URL.revokeObjectURL(url)
  }

  const commitName = () => {
    setEditingName(false)
    if (activeWorkflow && draftName.trim()) {
      renameWorkflow(activeWorkflow.id, draftName)
    }
  }

  return (
    <div
      ref={containerRef}
      className={cn(
        'workflow-canvas-root isolate relative h-full w-full overflow-hidden bg-black select-none',
        isHandMode && 'workflow-canvas-hand',
      )}
    >
      {/* 顶部浮层 Header（对齐 t3code 46px 顶栏拖拽区，右侧留出 Electron 窗口控制按钮间距） */}
      <div className="drag-region absolute top-0 right-0 left-0 z-30 flex h-[var(--workspace-topbar-height)] items-center justify-between gap-3 px-4 pr-36">
        <div className="no-drag flex items-center gap-2.5 rounded-xl border border-white/[0.08] bg-[#111111]/88 px-3 py-1.5 text-white shadow-[0_8px_28px_rgba(0,0,0,0.45)] backdrop-blur-2xl">
          <div className="flex size-6 items-center justify-center rounded-lg bg-fuchsia-500/20 text-fuchsia-300">
            <Workflow className="size-3.5" />
          </div>
          {editingName ? (
            <input
              type="text"
              autoFocus
              value={draftName}
              onChange={(e) => setDraftName(e.target.value)}
              onBlur={commitName}
              onKeyDown={(e) => {
                if (e.key === 'Enter') commitName()
                if (e.key === 'Escape') {
                  e.preventDefault()
                  e.stopPropagation()
                  setEditingName(false)
                }
              }}
              className="w-48 rounded-md bg-white/10 px-2 py-0.5 text-sm font-medium text-white outline-none ring-1 ring-white/30"
            />
          ) : (
            <button
              type="button"
              onClick={() => {
                setDraftName(activeWorkflow?.name ?? '')
                setEditingName(true)
              }}
              title="点击重命名工作流"
              className="max-w-[260px] truncate text-sm font-medium text-white/95 transition hover:text-white"
            >
              {activeWorkflow?.name ?? '工作流编排'}
            </button>
          )}
          <span className="rounded-full border border-white/10 bg-white/[0.06] px-2 py-0.5 text-[11px] tabular-nums text-white/60">
            {nodes.length} 节点 · {edges.length} 连线
          </span>
        </div>

        <div className="no-drag flex items-center gap-1.5 rounded-xl border border-white/[0.08] bg-[#111111]/88 p-1 shadow-[0_8px_28px_rgba(0,0,0,0.45)] backdrop-blur-2xl">
          <WorkflowLibraryPopover
            workflows={workflows}
            activeWorkflowId={activeWorkflowId}
            defaultWorkflowId={defaultWorkflowId}
            hydrated={hydrated}
            busy={libraryBusy}
            onSelect={setActiveWorkflow}
            onCreate={() => createWorkflow()}
            onDuplicate={(id) => libraryAction('duplicate', id)}
            onDelete={deleteWorkflow}
            onImportJson={importWorkflow}
            onError={setLibraryError}
          />
          <button type="button" aria-label="全局默认工作流" aria-pressed={isDefault} title={isDefault ? '取消全局默认' : '设为全局默认'}
            disabled={libraryBusy || !hydrated} onClick={() => void libraryAction('default')}
            className={cn('grid size-7 place-items-center rounded-lg hover:bg-white/10 disabled:opacity-40', isDefault ? 'text-amber-300' : 'text-white/60')}>
            <Star className={cn('size-4', isDefault && 'fill-current')} />
          </button>
          <WorkflowBotPicker disabled={!activeWorkflow || !hydrated || libraryBusy || syncConflict || !!syncError}
            onPick={({ botId, targetKind, title }) => {
              const rect = containerRef.current?.getBoundingClientRect()
              if (!rect) return
              const center = screenToFlowPosition({ x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 })
              const position = { x: center.x - 132, y: center.y - 70 }
              // Search outward from the viewport centre without covering existing nodes.
              for (let i = 0; nodes.some(n => Math.abs(n.position.x - position.x) < 285
                && Math.abs(n.position.y - position.y) < 175) && i < 100; i++) {
                const angle = i * 2.4
                position.x = center.x - 132 + Math.round(Math.cos(angle) * 300 * Math.sqrt(1 + i / 5))
                position.y = center.y - 70 + Math.round(Math.sin(angle) * 190 * Math.sqrt(1 + i / 5))
              }
              useWorkflowStore.getState().addNode('bot', position, { botId, targetKind, title })
            }} />
          <button
            type="button"
            onClick={() => {
              if (typeof window !== 'undefined') {
                deleteWorkflowViewportCache(window.localStorage, activeWorkflowId)
              }
              resetActiveWorkflowToTemplate()
              window.requestAnimationFrame(() => {
                window.requestAnimationFrame(() => {
                  void fitView({ padding: 0.22, maxZoom: WORKFLOW_FIT_MAX_ZOOM, duration: 220 }).finally(() => {
                    persistViewportNow(activeWorkflowId, getViewport())
                  })
                })
              })
            }}
            title="恢复默认示例工作流"
            className="inline-flex h-7 items-center gap-1.5 rounded-xl px-2.5 text-xs text-white/75 transition hover:bg-white/10 hover:text-white"
          >
            <RotateCcw className="size-3.5" />
            <span className="hidden xl:inline">重置示例</span>
          </button>
          <button
            type="button"
            onClick={handleExport}
            title="导出当前工作流 JSON"
            className="inline-flex h-7 items-center gap-1.5 rounded-xl bg-white/12 px-2.5 text-xs font-medium text-white transition hover:bg-white/20"
          >
            <Download className="size-3.5" />
            <span className="hidden xl:inline">导出 JSON</span>
          </button>
        </div>
      </div>

      {providerSettings && <SettingsDialog open onOpenChange={(open) => {
        setProviderSettings(open)
        if (!open) void refreshCatalog().catch((error) => setLibraryError(String(error)))
      }} initialTab="providers" />}
      {conversationId && <div className="absolute top-14 right-5 z-30 flex items-center gap-3 rounded-lg border border-white/10 bg-[#17171c] px-3 py-2 text-xs text-white/65">
        <span>会话关联编排</span>
        <button type="button" disabled={libraryBusy} className="text-white hover:underline"
          onClick={() => void libraryAction('conversationCopy')}>复制为本会话副本</button>
      </div>}
      {(syncError || libraryError) && <div className="absolute top-14 left-5 z-40 flex max-w-lg flex-wrap gap-2 rounded-lg bg-red-950 p-2.5 text-xs text-red-100" role="alert">
        <span>{syncError || libraryError}</span>
        {syncConflict && <>
          <button type="button" className="underline" onClick={() => void resolveConflict(true).catch((error) => setLibraryError(String(error)))}>保留编辑并重试</button>
          <button type="button" className="underline" onClick={() => void resolveConflict(false).catch((error) => setLibraryError(String(error)))}>采用服务器版本</button>
        </>}
        {!hydrated && <button className="underline" onClick={hydrate}>重新加载</button>}
      </div>}

      <ReactFlow
        className={cn(!viewportReady && 'opacity-0')}
        nodes={nodes}
        edges={edges}
        nodeTypes={NODE_TYPES}
        edgeTypes={EDGE_TYPES}
        defaultViewport={defaultViewport}
        onInit={() => setFlowInitialized(true)}
        onViewportChange={handleViewportChange}
        onMoveEnd={handleMoveEnd}
        onNodesChange={onNodesChange}
        onEdgesChange={onEdgesChange}
        onConnect={onConnect}
        onNodeDragStart={pushHistory}
        onNodeClick={(_, node) => {
          closeContextMenu()
          if (node.data.kind !== 'agent' && useWorkflowStore.getState().selectedNodeId === node.id) setInspectorOpen(true)
        }}
        onPaneClick={() => {
          setContextMenu(null)
          setSelectedNodeId(null)
        }}
        onPaneContextMenu={handlePaneContextMenu}
        connectionLineComponent={WorkflowConnectionLine}
        snapToGrid={snapEnabled}
        snapGrid={SNAP_GRID}
        minZoom={WORKFLOW_MIN_ZOOM}
        maxZoom={WORKFLOW_MAX_ZOOM}
        proOptions={PRO_OPTIONS}
        panOnDrag={isHandMode ? [0, 1] : [1]}
        selectionOnDrag={!isHandMode}
        selectionMode={SelectionMode.Partial}
        panOnScroll
        zoomOnDoubleClick={false}
        deleteKeyCode={['Delete', 'Backspace']}
      >
        <DotMatrixCanvas gridStep={SNAP_GRID[0]} />
        <WorkflowControls />
        {hydrated && nodes.length === 0 && <div className="pointer-events-none absolute inset-0 z-[5] grid place-items-center px-6">
          <div className="max-w-md text-center">
            <p className="pb-3 text-sm text-white/55">点击「选择 Bots」添加 Bot 或群聊，也可以右键画布选择本机 Agent</p>
            <div className="nodrag nopan pointer-events-auto">
              <ExternalAgentChoices compact onConfigure={() => setProviderSettings(true)} onPick={async (entry) => {
                const rect = containerRef.current?.getBoundingClientRect()
                if (!rect) return
                await addExternalAgent(entry, screenToFlowPosition({
                  x: rect.left + rect.width / 2 - 132, y: rect.top + rect.height / 2 - 55,
                }, { snapToGrid: snapEnabled }))
              }} />
            </div>
          </div>
        </div>}
        {contextMenu && <WorkflowContextMenu key={`${contextMenu.clientX}:${contextMenu.clientY}`}
          menu={contextMenu} onClose={closeContextMenu} onConfigure={() => setProviderSettings(true)} />}
        {showDock && selected && <WorkflowNodeEditDock key={`dock:${activeWorkflowId}:${selected.id}`}
          node={selected} workflowId={activeWorkflowId} hidden={dragging} />}
        {inspectorOpen && selected && <WorkflowNodeInspector key={`inspector:${activeWorkflowId}:${selected.id}`} />}
      </ReactFlow>
    </div>
  )
}

export function WorkflowEditor() {
  return (
    <ReactFlowProvider>
      <WorkflowEditorInner />
    </ReactFlowProvider>
  )
}
