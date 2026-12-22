# Message Search

## Purpose

Find public messages across conversations from the user interface.

Design references include [16-message-search](../../../docs/architecture/16-message-search.md).

## Requirements

### Requirement: Searchable text

User search SHALL index text parts only, keep the index synchronized with message edits and removal, and exclude thinking, tools and artifact bodies.

#### Scenario: Short literal query
- **WHEN** the query contains fewer than three Unicode code points
- **THEN** literal substring matching finds public text and selecting a result opens the conversation at the matching message. Agent history lookup remains conversation-scoped.
