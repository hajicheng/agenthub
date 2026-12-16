## Decisions

- Retain the existing revisioned WebSocket editing workflow. Treat selection and dragging as local canvas state.
- Project the Agent editor from React Flow's measured node position into the canvas overlay so control sizes stay constant across zoom levels.
- Use provider capability snapshots for model and effort selection. Create the Agent binding on demand using the existing provider API.
- Settings include a local Provider entry point for a fresh installation. Worktree output shows the recorded diff and can copy a reviewed commit's merge command.
- Flush pending graph edits before starting a run or duplicating a definition. Use the server's atomic conversation binding when copying from a bound conversation.

- A single-node launch uses the current graph and optional conversation binding. The paused-run inspector exposes a separate action for reusing the frozen graph and upstream context.
- The dock pans once for initial visibility. Popup dismissal and title-edit cancellation preserve canvas selection. Workflow switches clear the previous conversation and selection.
