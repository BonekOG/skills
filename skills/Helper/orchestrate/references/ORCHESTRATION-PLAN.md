# Orchestration plan

Copy this into the working notes for a task with more than two workstreams. Replace the placeholders and delete sections that do not apply.

## Context

- **Owner**: <parent session>
- **Outcome**: <the result the user asked for>
- **Acceptance**: <observable checks that prove completion>
- **Repository and branch**: <path and branch>
- **Worktree**: <path, if separate>
- **Non-goals**: <what this orchestration will not do>
- **Constraints**: <permissions, budget, deadline, compatibility, user decisions>

## Workstreams

| ID  | Outcome          | Owner and unit                    | Inputs                 | Deliverable          | Dependencies | Write surface        | Status  |
| --- | ---------------- | --------------------------------- | ---------------------- | -------------------- | ------------ | -------------------- | ------- |
| A   | <bounded result> | <parent, subagent, or subsession> | <spec, paths, commits> | <artifact or answer> | <none or ID> | <paths or read-only> | planned |
| B   | <bounded result> | <parent, subagent, or subsession> | <spec, paths, commits> | <artifact or answer> | <A>          | <paths or read-only> | planned |

## Operating modes

| ID | Profile                                    | Sandbox                                          | Approval | Extra access                                           |
| -- | ------------------------------------------ | ------------------------------------------------ | -------- | ------------------------------------------------------ |
| A  | <parent, research, implementation, review> | <read-only, workspace-write, danger-full-access> | `never`  | <network, global install, paths outside the workspace> |
| B  | <parent, research, implementation, review> | <read-only, workspace-write, danger-full-access> | `never`  | <network, global install, paths outside the workspace> |

Record each workstream's mode before launch and keep it as narrow as the job allows. The settings for each job are in [CODEX-MECHANICS.md](CODEX-MECHANICS.md), section "Permissions".

## Integration

- **Integration owner**: <usually the parent>
- **Merge order**: <IDs in dependency order>
- **Shared artifacts**: <files, generated outputs, lockfiles, migrations>
- **Conflict plan**: <how conflicting changes or findings are resolved>

## Verification

- <command or review step that proves the integrated result>
- <command or review step that proves the user-facing behavior>
- <check that covers the seams between workstreams>

## Risks and stop conditions

- <risk and the check that detects it>
- <action that needs a scope decision before it runs>
- <condition under which the orchestration stops instead of expanding>

## Worker briefs

For each workstream, include the brief from
[DELEGATION.md](DELEGATION.md). At minimum: outcome, context pointers,
scope, non-goals, operating mode, write surface, definition of done, evidence, stop conditions, and
return format.
