---
name: orchestrate
description: Use when the user asks for an orchestrator or orchestration, wants work distributed across subagents, custom agents, or sessions, or needs a large task split into coordinated workstreams with delegation, integration, and verification.
---

# Orchestrate

Orchestration keeps one owner for the outcome and moves bounded, independent work into contexts that can do it well. The parent session owns the plan, the user conversation, decisions, integration, and the final verification.

When the user asks for orchestration, treat it as a mandate to plan and coordinate. Read the repository and the available tools first. Make routine choices yourself; ask only about constraints that change the plan, such as budget, deadline, target branch, or a decision only the user can make.

## Start with an orchestration contract

Write down the outcome, the acceptance checks, the workstreams, the operating mode for each worker, the integration path, and the stop conditions. Use [references/ORCHESTRATION-PLAN.md](references/ORCHESTRATION-PLAN.md) when the work has more than two workstreams.

A good contract answers:

- What result is being produced, and what proves it is done?
- Which parts can move independently, and which must wait?
- Who owns each artifact, and where do results come together?
- Under which sandbox mode and approval policy does each workstream run?
- What is out of scope, and when must a worker stop and ask?

## Fit the sandbox and approval policy to the job

Approval policy and sandbox mode decide whether a workstream can run at all. Choose both from the job before you assign it. A sandbox that is too narrow fails the write or command the brief asked for; an approval that nobody grants leaves the worker waiting or blocked. Both look like a broken agent and are setup errors.

Approval is part of the assignment. Grant it when you hand out the work, and record the choice in the plan. The orchestration answers approval questions itself and stays accountable for what it allows; the user decides scope and outcome, not permissions.

The job-to-mode table and the Codex settings behind it are in [references/CODEX-MECHANICS.md](references/CODEX-MECHANICS.md), section "Permissions".

## Pick the right layers

A workstream combines layers: a subsession gives it its own context and lifetime, a profile sets the session's operating mode, and a custom agent gives a subagent its role. Keep the profile set small and name the profiles for operating modes, such as research, implementation, and review.

[references/DELEGATION.md](references/DELEGATION.md) owns the decision matrix, the profile guidance, and the brief format.

## Standard orchestrator agent

[agents/orchestrator.toml](agents/orchestrator.toml) is installed with this skill at `${CODEX_HOME:-$HOME/.codex}/agents/orchestrator.toml`. Use it as the orchestrator between intake and execution. It receives the assignment, splits it into workstreams, assigns them to subagents or custom agents, uses subsessions when a workstream needs its own context, tracks dependencies, steers blocked agents, and routes results. It does not read the repository, run commands, edit files, or execute a workstream; discovery and verification are workstreams it assigns. If nested delegation is unavailable, it returns the orchestration plan to the parent, which issues the assignments. The parent remains accountable for integration and final verification.

The skill still works without the agent. Use the agent when its standard instructions save you from repeating the orchestration contract in every brief.

## Run the orchestration

### 1. Fix the outcome and the boundaries

State the goal, deliverables, acceptance checks, and non-goals. Identify the repository, branch, worktree, and paths each workstream may touch. Note the decisions that belong to the user.

**Done when** each worker can tell whether its piece is finished and the parent knows how it will verify the whole.

### 2. Decompose into workstreams

Cut along artifacts, decisions, and ownership. Each workstream needs one owner, one output, its inputs, its definition of done, and its dependencies. Keep the integration work visible; it belongs to the parent.

Use the smallest number of workstreams that removes the real bottleneck. Do not parallelize steps that depend on each other's output.

**Done when** every workstream has a path, an output, a stop condition, and no two writers own the same file.

### 3. Choose the execution shape

Pick a pattern from [references/PATTERNS.md](references/PATTERNS.md): single owner, fan-out/fan-in, pipeline, competing designs, implement/review split, map-reduce, staged gate, or long-running subsession.

Read-heavy work fans out well. Write-heavy work needs isolation through worktrees or branches, or serialization. Competing designs help when the decision is genuinely open; they waste effort when the constraints already determine the answer.

**Done when** the topology, concurrency limit, and merge path are explicit.

### 4. Set the operating mode

Give every workstream the profile, sandbox mode, and approval policy its brief needs, and have them in place before the worker starts. Take the settings from the job-to-mode table in [references/CODEX-MECHANICS.md](references/CODEX-MECHANICS.md), and use a subsession with its own profile for a workstream that needs a different mode than the parent.

**Done when** every workstream can run its brief end to end without an approval prompt, and none has more access than its job needs.

### 5. Brief each worker

Every brief carries the outcome, context pointers, scope, non-goals, allowed write surface, constraints, stop conditions, output contract, and the instruction to ask rather than invent a missing fact. Use the brief format in [references/DELEGATION.md](references/DELEGATION.md).

Point to the spec, ticket, files, commits, or research notes instead of pasting large context. The brief should be enough to start without asking a question the repository can answer.

**Done when** each worker has a self-contained brief and a clear definition of done.

### 6. Assign and coordinate

Start independent work together and respect the concurrency limit. Keep the parent free for decisions, steering, and integration instead of filling its context with raw logs.

Track each workstream as planned, running, blocked, returned, or integrated. Communicate at meaningful checkpoints: the plan, a material change, a blocker, and the final result.

**Done when** every workstream is returned, cancelled, or marked partial, and the parent has the artifacts it needs.

### 7. Integrate and verify

The parent reviews the actual diffs and artifacts, resolves conflicts, runs the acceptance checks, and compares the result with the original goal. A worker's summary is evidence to inspect, not proof that the work is correct.

Check the seams: interfaces, duplicated work, inconsistent terminology, and tests that pass alone but fail together.

**Done when** the acceptance checks pass on the integrated result, or the remaining failures and risks are stated plainly.

### 8. Close the loop

Record durable decisions and handoff notes where the next session will look. Close worktrees and threads that are no longer needed. Report what changed, what was verified, what remains uncertain, and what the user should decide next.

## Rules that keep orchestration honest

- Keep one accountable owner. Delegation moves work; it does not move responsibility.
- Give every worker a stop condition and an output contract.
- Use one writer per artifact, and isolate or serialize concurrent writes.
- Prefer context pointers to copied context, and summaries to raw transcripts.
- Use profiles for operating conditions and workstreams for decomposition.
- Bring decisions that belong to the user back as options and tradeoffs.
- Stop fan-out when token cost, coordination cost, or conflict risk exceeds the gain.
- Verify the integrated result yourself; do not accept a worker's self-report as proof.
- For concrete Codex mechanics, see [references/CODEX-MECHANICS.md](references/CODEX-MECHANICS.md).
