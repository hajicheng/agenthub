## Decisions

- The creation form loads the workflow library on open and represents an explicit opt-out separately from the initial default. The backend derives the workflow roster and allocates the conversation workspace.
- The preview groups parallel nodes and omits control-only stages. Nested workflows appear as their own steps.
- The conversation header calls the existing atomic copy-and-bind API when making a private copy.
- In a bound conversation, a target before ` -- ` or a quoted exact workflow name or ID selects a workflow. Other task text is passed intact to the bound workflow. Unbound conversations retain legacy name and ID lookup.
