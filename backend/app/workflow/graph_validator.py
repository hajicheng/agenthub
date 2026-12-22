from collections import defaultdict
from typing import Annotated, Any, Callable, Literal

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, ConfigDict, Field

from app.workflow.cron import validate_cron

NodeKind = Literal['start', 'agent', 'condition', 'output', 'human_gate', 'script', 'loop', 'sub_workflow', 'bot']


class GateOption(BaseModel):
    label: str = Field(min_length=1, max_length=200)
    description: str = Field(default='', max_length=500)


AcpConfigString = Annotated[str, Field(max_length=128)]


class NodeProviderOptions(BaseModel):
    model_config = ConfigDict(extra='forbid')

    reasoningEffort: str | None = Field(default=None, max_length=64)
    interactionMode: str | None = Field(default=None, max_length=64)
    acpConfig: dict[AcpConfigString, AcpConfigString] = Field(default_factory=dict, max_length=16)


class NodeData(BaseModel):
    kind: NodeKind
    title: str = Field(min_length=1)
    description: str = ''
    agentId: str | None = None
    botId: str | None = None
    targetKind: Literal['bot', 'group'] | None = None
    providerInstanceId: str | None = Field(default=None, max_length=128)
    modelId: str | None = Field(default=None, max_length=200)
    providerOptions: NodeProviderOptions | None = None
    approvalMode: Literal['ask', 'auto', 'full'] | None = None
    prompt: str | None = None
    expression: str | None = None
    allowTools: bool = True
    threadMode: Literal['isolated', 'reuse'] = 'isolated'
    reuseFromNodeId: str | None = None
    timeoutSeconds: int = Field(default=600, ge=1, le=86400)
    outputType: Literal['message', 'artifact'] = 'message'
    outputFormat: Literal['markdown', 'code', 'html', 'ppt'] = 'markdown'
    inputPrompt: str | None = None
    triggerType: Literal['manual', 'message', 'schedule', 'webhook'] = 'manual'
    cronExpression: str | None = None
    workspaceStrategy: Literal['shared', 'worktree'] = 'shared'
    outputSchema: dict[str, Any] | None = None
    schemaRetries: int = Field(default=2, ge=0, le=2)
    fallbackAgentId: str | None = None
    # Phase 3: human_gate
    gateMode: Literal['approve', 'choice'] = 'approve'
    gatePrompt: str | None = None
    gateOptions: list[GateOption] = Field(default_factory=list, max_length=8)
    gateMultiSelect: bool = False
    # Phase 3: script
    command: str | None = None
    failOnNonZero: bool = True
    # Phase 3: loop
    maxIterations: int = Field(default=3, ge=1, le=20)
    # Phase 3: sub_workflow
    subWorkflowId: str | None = None
    subWorkflowInput: str | None = None


class Position(BaseModel):
    x: float
    y: float


class Node(BaseModel):
    id: str = Field(min_length=1, max_length=128)
    type: Literal['workflowNode'] = 'workflowNode'
    position: Position
    data: NodeData


class Edge(BaseModel):
    id: str = Field(min_length=1, max_length=128)
    source: str
    target: str
    sourceHandle: str | None = None
    targetHandle: str | None = None
    type: str = 'workflowEdge'
    data: dict[str, str] | None = None


class Graph(BaseModel):
    nodes: list[Node] = Field(default_factory=list, max_length=500)
    edges: list[Edge] = Field(default_factory=list, max_length=2000)


def validate_canvas(graph: Graph) -> None:
    ids = {node.id for node in graph.nodes}
    if len(ids) != len(graph.nodes) or len({edge.id for edge in graph.edges}) != len(graph.edges):
        raise ValueError('Graph contains duplicate element IDs')
    if any(edge.source not in ids or edge.target not in ids for edge in graph.edges):
        raise ValueError('An edge references a missing node')
    for node in graph.nodes:
        if node.data.kind == 'start' and node.data.triggerType == 'schedule' and node.data.cronExpression:
            validate_cron(node.data.cronExpression)


class LoopRegion:
    def __init__(self, loop_id: str, target_id: str, body: list[str], max_iterations: int):
        self.loop_id = loop_id
        self.target_id = target_id
        self.body = body
        self.max_iterations = max_iterations


class Plan:
    def __init__(self, graph: Graph, agents: set[str], *, single_node: str | None = None,
                 workflow_id: str | None = None,
                 workflow_loader: Callable[[str], dict] | None = None,
                 call_stack: tuple[str, ...] = ()):
        validate_canvas(graph)
        self.nodes = {node.id: node for node in graph.nodes}
        self.incoming: dict[str, list[Edge]] = defaultdict(list)
        self.back_edges: list[Edge] = []
        self.loops: dict[str, LoopRegion] = {}

        for edge in graph.edges:
            source = self.nodes[edge.source]
            kind = source.data.kind
            if kind == 'condition' and edge.sourceHandle not in ('true', 'false'):
                raise ValueError(f'Condition edge {edge.id} requires a true or false branch')
            if kind == 'human_gate' and source.data.gateMode == 'approve' and edge.sourceHandle not in (None, 'approve', 'reject'):
                raise ValueError(f'Human gate edge {edge.id} handle must be approve, reject, or empty')
            if kind == 'loop':
                if edge.sourceHandle not in ('repeat', 'exit'):
                    raise ValueError(f'Loop edge {edge.id} requires a repeat or exit branch')
                if edge.sourceHandle == 'repeat':
                    self.back_edges.append(edge)
                    continue
            self.incoming[edge.target].append(edge)

        self.ancestors: dict[str, set[str]] = {}
        pending = set(self.nodes)
        while pending:
            ready = [node_id for node_id in self.nodes if node_id in pending
                     and all(edge.source in self.ancestors for edge in self.incoming[node_id])]
            if not ready:
                raise ValueError('Workflow graph contains an uncontrolled cycle (use a loop node repeat branch)')
            for node_id in ready:
                upstream = [edge.source for edge in self.incoming[node_id]]
                self.ancestors[node_id] = set(upstream).union(*(self.ancestors[k] for k in upstream))
                pending.remove(node_id)

        repeat_by_loop: dict[str, list[Edge]] = defaultdict(list)
        for edge in self.back_edges:
            repeat_by_loop[edge.source].append(edge)
        for loop_id, edges in repeat_by_loop.items():
            if len(edges) > 1:
                raise ValueError(f'Loop node {loop_id} can have at most one repeat target')
            target_id = edges[0].target
            target_node = self.nodes[target_id]
            if target_node.data.kind in ('start', 'output') or target_id == loop_id:
                raise ValueError(f'Loop node {loop_id} must repeat to a body node (not start, output, or itself)')
            if target_id not in self.ancestors[loop_id]:
                raise ValueError(f'Loop node {loop_id} repeat target {target_id} must be a strict upstream ancestor')
            body = [key for key in self.ancestors if (key == target_id or target_id in self.ancestors[key])
                    and (key == loop_id or key in self.ancestors[loop_id])]
            if any(self.nodes[key].data.kind == 'output' for key in body):
                raise ValueError(f'Loop {loop_id} body cannot contain an output node')
            self.loops[loop_id] = LoopRegion(loop_id, target_id, body, self.nodes[loop_id].data.maxIterations)

        all_bodies: list[set[str]] = [set(region.body) for region in self.loops.values()]
        for i, first in enumerate(all_bodies):
            for second in all_bodies[i + 1:]:
                if first & second:
                    raise ValueError('Overlapping or nested loop regions are not allowed')

        if single_node is not None and single_node not in self.nodes:
            raise ValueError('Selected node does not exist')
        starts = {n.id for n in graph.nodes if n.data.kind == 'start'}
        if single_node is None and not self.nodes:
            raise ValueError('Workflow graph has no nodes')
        if single_node is None and any(self.incoming[key] for key in starts):
            raise ValueError('Start nodes cannot have predecessors')

        active_stack = (*call_stack, workflow_id) if workflow_id else call_stack
        if len(active_stack) > 6:
            raise ValueError('Sub-workflow nesting exceeds maximum depth (5)')

        self.scopes: dict[str, str] = {}
        consumers: dict[str, list[str]] = defaultdict(list)
        for key in self.ancestors:
            node = self.nodes[key]
            active_for_run = single_node is None or key == single_node
            if single_node is None and starts and key not in starts and not starts.intersection(self.ancestors[key]):
                raise ValueError(f'Node {key} is unreachable from a start node')
            kind = node.data.kind
            if kind == 'start' and node.data.triggerType == 'schedule' and active_for_run:
                if node.data.cronExpression:
                    validate_cron(node.data.cronExpression)
            if kind != 'agent':
                if any(value is not None for value in (node.data.modelId, node.data.providerOptions,
                                                       node.data.approvalMode, node.data.providerInstanceId)):
                    raise ValueError(f'Node {key} only supports provider overrides on Agent nodes')
                if node.data.fallbackAgentId or node.data.outputSchema or node.data.workspaceStrategy != 'shared':
                    raise ValueError(f'Node {key} only supports Phase 2 options on Agent nodes')
                if active_for_run:
                    self._validate_phase3_node(key, node, active_stack, agents, workflow_loader)
                continue
            if node.data.outputSchema is not None:
                try:
                    Draft202012Validator.check_schema(node.data.outputSchema)
                except SchemaError as exc:
                    raise ValueError(f'Node {key} has an invalid output schema: {exc.message}') from exc
            if node.data.fallbackAgentId and (node.data.fallbackAgentId not in agents
                                              or node.data.fallbackAgentId == node.data.agentId):
                raise ValueError(f'Node {key} needs a different available fallback Agent')
            if active_for_run and node.data.agentId not in agents:
                raise ValueError(f'Choose an available Agent for {node.data.title}')
            scope = key
            if node.data.threadMode == 'reuse':
                origin = node.data.reuseFromNodeId
                if origin not in self.ancestors[key] or origin not in self.scopes:
                    raise ValueError(f'Node {key} must reuse a strict upstream agent thread')
                if self.nodes[origin].data.agentId != node.data.agentId:
                    raise ValueError(f'Node {key} must reuse the same Agent')
                scope = self.scopes[origin]
                if any(previous not in self.ancestors[key] for previous in consumers[scope]):
                    raise ValueError(f'Parallel nodes cannot share the native thread for {scope}')
            self.scopes[key] = scope
            consumers[scope].append(key)

    def _validate_phase3_node(self, key: str, node: Node, active_stack: tuple[str, ...],
                              agents: set[str], workflow_loader: Callable[[str], dict] | None) -> None:
        kind = node.data.kind
        if kind == 'script':
            if not (node.data.command or '').strip():
                raise ValueError(f'Script node {node.data.title} requires a command')
        elif kind == 'human_gate':
            if node.data.gateMode == 'choice':
                labels = [opt.label.strip() for opt in node.data.gateOptions if opt.label.strip()]
                if len(labels) < 2 or len(set(labels)) != len(labels):
                    raise ValueError(f'Human gate {node.data.title} choice mode requires at least 2 unique options')
        elif kind == 'loop':
            if not (node.data.expression or '').strip():
                raise ValueError(f'Loop node {node.data.title} requires a repeat condition expression')
            if key not in self.loops:
                raise ValueError(f'Loop node {node.data.title} requires a repeat outgoing edge to an upstream node')
            out_handles = {e.sourceHandle for edges in self.incoming.values() for e in edges if e.source == key}
            if 'exit' not in out_handles:
                raise ValueError(f'Loop node {node.data.title} requires an exit outgoing edge')
        elif kind == 'bot':
            if not (node.data.botId or '').strip():
                raise ValueError('请选择一个 Bot 或群聊')
        elif kind == 'sub_workflow':
            sub_id = (node.data.subWorkflowId or '').strip()
            if not sub_id:
                raise ValueError(f'Sub-workflow node {node.data.title} requires a target workflow')
            if sub_id in active_stack:
                raise ValueError(f'Recursive sub-workflow cycle detected involving {sub_id}')
            if workflow_loader is not None:
                sub_wf = workflow_loader(sub_id)
                Plan(Graph.model_validate(sub_wf), agents, workflow_id=sub_id,
                     workflow_loader=workflow_loader, call_stack=active_stack)
