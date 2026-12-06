# Persistence (Delta)

## ADDED Requirements

### Requirement: SQLite SHALL persist external provider instances and native session bindings

The database bootstrap SHALL create `provider_instances` and `provider_sessions` tables and add `provider_instance_id` and `provider_options_json` columns to `agents` via backward-compatible migrations.

#### Scenario: Existing database upgrades cleanly
- **WHEN** AgentHub starts against an existing SQLite database without external provider tables
- **THEN** bootstrap creates `provider_instances` and `provider_sessions` and adds nullable/defaulted columns on `agents`
- **AND** existing agents, conversations, and messages remain intact.

#### Scenario: Conversation deletion cascades external session bindings
- **WHEN** a conversation is deleted
- **THEN** all associated `provider_sessions` rows are deleted via `ON DELETE CASCADE`.
