## ADDED Requirements

### Requirement: Settings SHALL persist the optional default workflow

The singleton settings row SHALL store a nullable foreign key to the workflow library.

#### Scenario: A user deletes the global default workflow
- **WHEN** the selected workflow is deleted
- **THEN** SQLite clears the default reference.
