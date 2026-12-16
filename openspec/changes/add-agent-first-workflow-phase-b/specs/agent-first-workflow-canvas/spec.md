## ADDED Requirements

### Requirement: The canvas SHALL allow direct external Agent insertion

New workflow definitions SHALL open on a blank canvas. The context menu SHALL show enabled eligible external Agents and group flow control nodes under a collapsed item.

#### Scenario: An eligible provider has no Agent
- **WHEN** a user chooses that provider in the canvas menu
- **THEN** the canvas ensures an Agent binding and selects a new Agent node at the insertion position.

### Requirement: The canvas SHALL project an editor under the selected Agent

A single selected Agent SHALL show an editor below its card that supports prompt changes, runtime overrides, and node execution. The advanced inspector SHALL open on explicit request for Agent nodes.

#### Scenario: The selection changes during editing
- **WHEN** the user deselects the node, selects multiple nodes, or drags the node
- **THEN** the projected editor closes and pending prompt edits are preserved.

### Requirement: The workflow editor SHALL manage default and conversation copy actions

The workflow editor SHALL expose setting or clearing the global default and SHALL permit a conversation-linked flow to be copied and rebound atomically.

#### Scenario: A user duplicates a conversation-linked workflow
- **WHEN** the user selects the conversation copy action
- **THEN** the editor opens the new definition and the conversation is bound to it.
