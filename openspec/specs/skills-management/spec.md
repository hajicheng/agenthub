# Skills Management

## Purpose

Manage a central skill library and distribute selected skills to local targets.

Design references include [23-skills-management](../../../docs/architecture/23-skills-management.md).

## Requirements

### Requirement: Per-target distribution

The library SHALL store managed skills under the data directory and track each skill and target independently. Unmanaged discoveries MUST remain separate until imported.

#### Scenario: Selective installation
- **WHEN** the user enables one target for a skill
- **THEN** the system links or copies the managed skill to that target without enabling other targets.

### Requirement: Runtime visibility

The built-in runtime SHALL advertise enabled skills and expose their instructions through read_skill without granting write access.

#### Scenario: Skill lookup
- **WHEN** an agent requests a skill outside its available set
- **THEN** the tool refuses the lookup.
