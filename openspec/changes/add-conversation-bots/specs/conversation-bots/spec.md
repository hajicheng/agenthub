## Purpose

Provide named, persistent bot conversations with a dedicated sidebar tab and independent workflow publishing.

## ADDED Requirements

### Requirement: Persistent bot conversations
The system SHALL group unarchived Bots separately from recent conversations and preserve Bot identity across reload, rename, archive and restore.

#### Scenario: Create a single-agent Bot
- **WHEN** the user names a Bot and selects one Agent
- **THEN** the system opens a dedicated conversation and workspace with that Agent, regardless of the default workflow

#### Scenario: Archive and restore
- **WHEN** a Bot is archived and later restored
- **THEN** the same conversation returns to Bots with its history intact

### Requirement: Bot identity and execution settings
Bot creation SHALL persist the chosen identity, project, approval policy and supported Agent model settings atomically, independently from shared Agent definitions.

#### Scenario: Run with a saved identity
- **WHEN** a user creates a Bot with a purpose and an Agent model override and sends a message
- **THEN** the adapter receives the Bot identity, purpose and selected model while ordinary chats with that Agent remain unaffected

#### Scenario: Open Bot creation
- **WHEN** the user opens the Bots creation dialog
- **THEN** the dialog offers an editable avatar, name, purpose, local host, searchable Agent and model picker, optional project and approval policy, with a separate workflow selection

### Requirement: Publish workflow copies
The system SHALL create a Bot from a saved workflow revision atomically with independent copies of the root and referenced workflows and without inheriting automatic triggers.

#### Scenario: Publish from the canvas
- **WHEN** a user publishes saved edits from the canvas and later edits the source
- **THEN** messages to the new Bot use the published copy including its copied sub-workflows

#### Scenario: Failed publication
- **WHEN** the revision is stale, the graph is invalid or workspace creation fails
- **THEN** no new Bot or partial workflow copy remains

### Requirement: Bot groups
The system SHALL keep Bots in a separate tab above workflows and allow groups of distinct named Bots to share one conversation.

#### Scenario: Two identities backed by one Agent
- **WHEN** the user creates a group from two Bots using the same Agent and sends a message to everyone
- **THEN** one user message is stored and each Bot replies with its own identity and model configuration

#### Scenario: Direct a group message
- **WHEN** one or more members are addressed with @
- **THEN** only addressed members receive the turn, overriding the default audience

### Requirement: Manual workflow import
The workflow canvas SHALL provide a searchable picker for individual Bots and Bot groups.

#### Scenario: Add only by selection
- **WHEN** a user opens or dismisses the picker without choosing an item
- **THEN** the graph remains unchanged

#### Scenario: Execute one group node
- **WHEN** a user selects a group and runs the graph
- **THEN** the canvas stores one node and its combined member outputs reach downstream nodes
