## ADDED Requirements

### Requirement: New conversations SHALL support the workflow library

The conversation creation form SHALL show the saved workflow library, preselect its global default when configured, and permit choosing a different workflow or an ordinary conversation. The selected workflow SHALL be previewed, and the server SHALL derive its required Agents.

#### Scenario: A user creates a conversation with the global default
- **WHEN** the creation form opens with a global default configured
- **THEN** the form preselects that workflow and shows its Agent preview
- **AND** submitting binds the workflow and derives the roster.

#### Scenario: A user opts out of the default
- **WHEN** the user selects an ordinary conversation
- **THEN** the form restores manual Agent selection and creates the conversation without a workflow binding.

### Requirement: Bound conversations SHALL expose workflow actions

The conversation header SHALL identify its workflow and expose launching, opening the canvas, and duplicating with an atomic rebind. The workflow slash command SHALL pass unqualified task text to the bound workflow.

#### Scenario: A user copies an existing binding
- **WHEN** the user invokes the conversation copy action
- **THEN** the new copy is bound to that conversation and opened in the canvas.

#### Scenario: A user sends an unqualified workflow task
- **WHEN** an existing conversation with a bound workflow sends an unqualified workflow slash task
- **THEN** the workflow runs with the task text in that conversation's workspace.

#### Scenario: A user explicitly selects another workflow
- **WHEN** a bound conversation identifies another workflow before ` -- ` or starts the command arguments with its exact quoted name or ID
- **THEN** that workflow runs with the remaining task text.
