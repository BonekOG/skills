# Orchestration patterns

Choose a pattern from the dependency graph and the write surface, not from the number of agents available. Patterns can be combined when the work has distinct phases.

## Single owner

**Use when** the work is small, sequential, or tightly coupled, or when the cost of explaining it exceeds the cost of doing it.

**Shape** the parent session does the work and keeps its own context. It may still use a subagent for a bounded search or a second opinion.

**Watch out** for spawning workers to look busy. A single owner is the correct answer for many tasks.

## Fan-out and fan-in

**Use when** several tasks can run independently and return bounded results, especially read-heavy work such as exploration, review axes, test triage, or documentation checks.

**Shape** define the axes, launch the workers together, wait for all of them, then let the parent deduplicate, resolve conflicts, and produce one result. Give every worker the same output schema.

**Watch out** for overlapping scopes, inconsistent terminology, and token cost. Fan-out multiplies work; use it when parallelism changes the outcome or the wall-clock time materially.

## Pipeline

**Use when** each stage needs the previous stage's output: research, then design, then implementation, then review.

**Shape** one owner per stage. Each stage produces an artifact that the next stage can consume without reading the previous conversation. Put a gate between stages when the output changes the plan.

**Watch out** for starting downstream work early. A pipeline is not a fan-out with arrows; the dependency is real.

## Competing designs

**Use when** a design decision is genuinely open and the cost of a bad choice is high.

**Shape** launch two to four workers with different constraints or values, not different wording of the same brief. Fix the evaluation criteria first. The parent compares the proposals and makes the decision.

**Watch out** for diversity theater. If the constraints determine the answer, one design is enough. If the workers share the same assumptions, they will produce the same design.

## Implement and review split

**Use when** code changes need independent scrutiny, or when the implementer is likely to rationalize its own choices.

**Shape** an implementer produces a branch or diff and test evidence. A separate reviewer receives the spec and the diff, not the implementer's rationale. The parent triages the findings and applies the fixes.

**Watch out** for a reviewer that only restates the implementer's summary. Give it the actual diff and a clear standard.

## Map-reduce

**Use when** a large corpus, repository, or document set must be examined consistently.

**Shape** shard by file, module, or section. Workers return structured findings with locations. The parent deduplicates, checks coverage, and synthesizes.

**Watch out** for inconsistent schemas and double counting. Define the shard boundaries and the finding format before launch.

## Long-running subsession

**Use when** work spans turns or days, needs its own branch or worktree, or needs a different profile from the parent.

**Shape** start a subsession with the full contract. It keeps its own context and returns periodic handoffs plus a final artifact. The parent integrates the result and remains the user's point of contact.

**Watch out** for stale context, unclear ownership, and a subsession that quietly expands its scope. Re-anchor on the contract at each handoff.

## Staged gate

**Use when** a step is risky, irreversible, or needs a scope decision: production changes, migrations, destructive cleanup, or external publication.

**Shape** a worker prepares the change and the evidence. The parent reviews it, the user decides whether the step happens, and one executor performs it. The gate is a decision point, not another worker.

**Watch out** for parallel execution of a gated step. The decision and the executor's profile must cover the action that actually runs.

## Write surfaces and merge order

- Give each file one writer. If two workstreams need the same file, serialize them or split the file first.
- Isolate parallel implementation in separate worktrees or branches. Do not let workers edit the same checkout concurrently.
- Merge in dependency order. The parent owns the integration branch and resolves conflicts.
- Generated files, lockfiles, migrations, and shared configuration are single-writer artifacts even when the surrounding code is parallel.
- If a merge reveals a design conflict, stop and decide; do not ask workers to merge each other's work.

## Concurrency and budget

Start with two to four concurrent workers. Read-only work can usually go wider; write-heavy work should stay narrower. Respect the platform's concurrency limit and the user's time and token budget.

Stop adding workers when the next one would mostly wait, duplicate, or create merge work. Parallelism is useful up to the point where coordination becomes the bottleneck.

## Failure handling

- **Blocked worker**: answer the question, supply the missing pointer, or reassign the work. Do not ask it to guess.
- **Partial result**: integrate the valid part, mark the gap, and decide whether a new worker is worth it.
- **Conflicting findings**: adjudicate from evidence, not by majority vote.
- **Scope drift**: stop the worker, restate the brief, and either narrow the task or approve the new scope.
- **Stale context**: refresh the pointers or start a fresh worker; do not keep patching a confused thread.
- **Merge conflict**: the parent resolves it against the original design and reruns the integrated checks.
- **Orphaned work**: close threads, remove temporary worktrees, and record anything that must survive.
