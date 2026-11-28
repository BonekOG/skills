# Delegation: subagents, subsessions, and profiles

Delegation is a context and ownership decision. Use the smallest unit that can own the work without polluting the parent's context.

## Terms

- **Parent session**: the session that owns the goal, the user conversation, the plan, integration, and final verification.
- **Subagent**: a delegated agent started by the current session for a bounded task. It gets a fresh context and returns a summary or artifact to the parent.
- **Subsession**: a separate top-level session or thread with its own context and lifecycle. Use it when work must survive beyond the current turn, needs its own branch or worktree, or needs a different operating profile. A subsession returns artifacts and a handoff, not just a chat reply.
- **Profile**: a named configuration layer for a session. It usually holds model, reasoning effort, approval policy, sandbox mode, and MCP or tool settings. A profile makes an operating mode repeatable; it does not define a workstream.
- **Custom agent**: a named agent configuration with its own instructions and, optionally, model settings. It launches a subagent in a role.

Platform names vary. In Codex, delegated work runs in an **agent thread**; a separate top-level chat or CLI session is the closest equivalent to a subsession. Verify the exact controls in the client you are using.

## Choosing the unit

| Work                                                      | Best unit                                         | Why                                                     | Watch out                                             |
| --------------------------------------------------------- | ------------------------------------------------- | ------------------------------------------------------- | ----------------------------------------------------- |
| A quick fact, file search, or single review question      | Subagent                                          | Fresh context and a bounded answer                      | Do not spawn one agent per file                       |
| Several independent review axes                           | Subagents in parallel                             | They cannot pollute each other's context                | Give each a distinct scope and a shared output format |
| A multi-stage investigation with durable notes            | Subsession                                        | Notes and decisions survive beyond one turn             | Give it a notes path and a handoff format             |
| Implementation in separate modules                        | Subagents or subsessions with separate worktrees  | Parallel work stays isolated                            | One writer per file; the parent integrates            |
| A different sandbox, approval policy, or MCP set          | Subsession with a profile                         | The profile changes the operating mode for that session | Do not assume a profile isolates individual subagents |
| A different model or reasoning level for one bounded task | Subagent with explicit settings or a custom agent | The parent can choose a model without a new session     | Keep the permissions of the parent                    |
| Competing designs for one decision                        | Parallel subagents with different constraints     | Independent proposals expose tradeoffs                  | Fix the evaluation criteria before launching          |
| A large refactor with tight coupling                      | Parent session                                    | Every step depends on the last                          | Do not parallelize the coupled core                   |
| A long migration or cutover                               | Subsession with gates                             | It spans turns and runs under its own profile           | Decide irreversible steps before it starts            |

## Using profiles well

Keep profiles few and name them for operating modes:

- **research**: documentation and web tools, enough reasoning to follow sources.
- **implementation**: the project's usual test and build tools.
- **review**: high reasoning, no edits to the branch under review.

The access level and approval policy for each mode are in the job-to-mode table in [CODEX-MECHANICS.md](CODEX-MECHANICS.md), section "Permissions". A profile stores those settings once, so a brief does not repeat them.

A profile should not encode one task's instructions. Put task-specific constraints in the brief or in a custom agent's instructions. If a profile starts accumulating exceptions for individual jobs, the decomposition or the profile boundary is wrong.

A profile applies to the session that loads it, so a workstream that needs a different operating mode than the parent runs in a **subsession** with that profile. This is the main reason to use a subsession instead of another subagent; [CODEX-MECHANICS.md](CODEX-MECHANICS.md) has the mechanics.

## Combining them

These combinations cover most orchestration requests:

1. **Parent plus read-only subagents.** Keep the parent on the normal profile, fan out searches or review axes, and collect summaries. This is the default for exploration.
2. **Research subsession, then parent integration.** Run the investigation in a subsession with the research profile. It writes notes to an agreed path and returns a short handoff. The parent cites the notes and keeps the raw reading out of its context.
3. **Implementation subsessions with separate worktrees.** Give each workstream its own branch or worktree and the implementation profile. Each returns a branch, a diff summary, and test evidence. The parent merges in dependency order and runs the integrated checks.
4. **Independent review subsession.** After integration, start a review session with the review profile. Give it the spec and the diff, not the implementer's rationale. The parent fixes the findings.
5. **Specialized custom agents in one session.** Use a reviewer, explorer, or implementer when the role differs but the permissions can stay the same. The parent still owns integration.
6. **Mixed topology.** A research subsession can feed several implementation subagents; each session keeps its own profile, while the parent coordinates the dependency graph.

Do not combine units just to use every mechanism. A single well-briefed subagent is often better than a subsession with a custom profile.

## Writing the brief

Every brief should stand on its own. Use this format:

```markdown
### Workstream <id>: <name>

**Outcome**
<The result this worker must produce.>

**Why**
<How it serves the overall goal.>

**Context**

- <Spec, ticket, repository path, commit, branch, or notes file.>
- <Which source is authoritative if they disagree.>

**Scope**

- May read: <paths, systems, or sources.>
- May write: <paths, branch, or worktree.>
- Must not touch: <paths, systems, or decisions.>

**Constraints**

- <Permissions, tools, compatibility, style, time, or budget.>

**Definition of done**

- <Observable checks that prove completion.>

**Evidence to return**

- <Commands run and results, file references, screenshots, or measurements.>

**Stop and ask when**

- <Missing fact, conflicting requirement, destructive action, or scope change.>

**Return format**

- Status: done | partial | blocked
- Result:
- Files changed:
- Checks run:
- Decisions and assumptions:
- Open questions and risks:
- Recommended next step:
```

Keep the brief short enough to read in one pass. Put large documents behind pointers and say which parts matter.

## Output contracts

Ask for the same shape from every worker so integration is mechanical:

- **Status**: done, partial, or blocked.
- **Result**: the answer or artifact, not a diary of the work.
- **Files changed**: paths and a one-line purpose for each.
- **Checks run**: exact commands and outcomes; say when a check was not run.
- **Decisions and assumptions**: anything the parent may need to revisit.
- **Open questions and risks**: unresolved facts and known weaknesses.
- **Next step**: the smallest sensible follow-up.

For read-only work, require file and line references and a confidence note. For implementation, require a diff summary and test evidence. For review, require findings ordered by severity and no unrequested edits.

## Context pointers

Point to the source of truth instead of copying it:

- repository paths and module boundaries;
- the spec, ticket, or decision record;
- branch names and commit hashes;
- research notes and previous handoffs;
- the exact commands that define the project's checks.

State which pointer wins when two sources conflict. A worker that has to guess which document is current will produce confident work in the wrong direction.

## Models, reasoning, and cost

Start with the parent's model and reasoning level. Raise reasoning for complex diagnosis, security review, architecture, or ambiguous requirements. Lower it for mechanical scans, extraction, and repetitive checks. Use a faster model for narrow, well-specified work and reserve the strongest configuration for the pieces where judgment matters.

Every additional worker repeats model and tool work. Fan-out is justified by wall-clock time, context isolation, or independent judgment, not by the appearance of activity.

## Sandbox, approval, and safety

Choose the narrowest sandbox mode and approval policy that let each workstream complete its brief, and set both before assignment. The job-to-mode table and the Codex settings behind it are in [CODEX-MECHANICS.md](CODEX-MECHANICS.md), section "Permissions".

Approval is part of the assignment: record the choice in the plan and in the brief, and answer approval questions inside the orchestration. The user decides scope and outcome, not permissions, and the wider mode stays with the workstream that needs it.

A custom agent can be told not to edit files, but that is an instruction, not a security boundary. When the boundary matters, use a profile and a subsession.

Irreversible or external side effects still need a scope decision from the user before the workstream starts. Put that decision in the brief and let the workstream run with the access it needs.

## Common mistakes

- Spawning workers before the outcome and acceptance checks are clear.
- Giving two workers write access to the same files.
- Writing a brief that says "investigate" without an output or stop condition.
- Using a profile as a task label or a substitute for decomposition.
- Assuming a subagent inherited a profile that only applies to a separate session.
- Running a workstream in a sandbox too narrow for its brief, then reading the failed write as a broken agent.
- Leaving a worker on an approval prompt nobody grants, or forwarding that question to the user.
- Trusting a summary instead of inspecting the diff, artifact, or test output.
- Keeping a failed worker running because restarting feels wasteful.
- Forgetting to close worktrees and threads after integration.
