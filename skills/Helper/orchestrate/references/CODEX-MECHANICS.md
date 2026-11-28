# Codex mechanics

Use this as a mapping for current Codex clients, not as a substitute for the client's documentation. Controls and names change; verify a flag or UI label before relying on it.

## Subagents

Ask for subagents directly, for example: "Review this branch with parallel subagents: one for security, one for test gaps, one for maintainability. Wait for all three and summarize the findings by category." Codex can also delegate when a skill or repository instruction asks for it.

Codex ships with built-in agents:

- `default`: general-purpose fallback.
- `worker`: execution-focused work.
- `explorer`: read-heavy codebase exploration.

Define custom agents in `~/.codex/agents/*.toml` for personal use or `.codex/agents/*.toml` for a repository. Each file needs `name`, `description`, and `developer_instructions`; optional settings include model, reasoning effort, verbosity, and disabled features or skills.

In the CLI, use `/subagents` to inspect and switch between agent threads. The app and IDE extension expose their own subagent panels or thread views. The parent collects the results into the final response.

## Profiles

In current Codex versions, a profile is a separate TOML file at `$CODEX_HOME/<profile-name>.config.toml`, selected with `codex --profile <profile-name>` or `codex exec --profile <profile-name>`. It overlays the base user configuration; put top-level keys in the profile file rather than nesting them under `[profiles.<name>]`.

Example read-only research profile:

```toml
# ~/.codex/research.config.toml
model = "gpt-6.2-sol"
model_reasoning_effort = "high"
approval_policy = "never"
sandbox_mode = "read-only"
```

Example implementation profile:

```toml
# ~/.codex/implementation.config.toml
model = "gpt-6.2-sol"
model_reasoning_effort = "medium"
approval_policy = "never"
sandbox_mode = "workspace-write"
```

Use the model names available to your account; the examples are placeholders for the current supported models. Keep profile files small and limited to the values that differ from the base configuration.

A profile applies to the session that loads it. A different model or reasoning level alone can come from an explicit spawn setting or a custom agent; a different sandbox, approval policy, or MCP set needs its own session, as Permissions describes.

## Sessions and threads

The parent is the main session or thread. A delegated subagent runs in an agent thread and reports back. A separate top-level chat, CLI session, or worktree checkout is the practical equivalent of a subsession: it has its own context and can load its own profile.

Use separate worktrees or branches for parallel implementation. A subagent can edit files in the parent's checkout, which is convenient for bounded changes and dangerous for concurrent writers. The parent owns the integration branch.

## Combining the mechanisms

| Goal                                    | Setup                                                                              |
| --------------------------------------- | ---------------------------------------------------------------------------------- |
| Many independent read-only checks       | Parent profile plus parallel subagents                                             |
| Durable research with notes             | Research subsession with a read-only profile; return a notes path and handoff      |
| Parallel implementation                 | Implementation subsessions or subagents with separate worktrees; parent integrates |
| Independent review after integration    | Review subsession with a read-only profile, or a reviewer custom agent             |
| Different model for one bounded task    | Spawn a subagent with that model, or use a custom agent                            |
| Different sandbox, approval, or MCP set | Start a subsession with a profile                                                  |

## Global agent settings

Global subagent settings live under `[agents]` in the Codex configuration:

- `agents.enabled`
- `agents.max_concurrent_threads_per_session`
- `agents.default_subagent_model`
- `agents.default_subagent_reasoning_effort`
- `agents.interrupt_message`

An explicit spawn request can select a model or reasoning effort. Otherwise, Codex resolves the custom agent, the `[agents]` defaults, and the parent's settings in the order documented for the installed version. Check the current configuration reference before depending on precedence.

## Permissions

Sandbox mode and approval policy decide what an agent can do, so treat them as part of the assignment:

| Job                                                     | `sandbox_mode`       | `approval_policy` |
| ------------------------------------------------------- | -------------------- | ----------------- |
| Read code, docs, or diffs; review; tests without writes | `read-only`          | `never`           |
| Edit code, run builds and tests inside the worktree     | `workspace-write`    | `never`           |
| Network, global installs, paths outside the workspace   | `danger-full-access` | `never`           |

An approval policy of `never` means the agent acts on what the sandbox allows and never waits for a confirmation. Codex also accepts `untrusted`, `on-failure`, and `on-request`, which stop the run to ask; a delegated workstream that hits one of those waits or fails, so `never` is the default for delegated work. With `never`, a sandbox that is too narrow fails only the actions outside it, which points to a wider mode for that workstream.

Subagents inherit the sandbox and approval settings of the parent turn. A custom agent can change its model and instructions, not its sandbox, approval policy, provider, or MCP configuration. To give one workstream wider access, run it in a subsession with its own profile.

`workspace-write` covers the workspace and its configured roots, which is enough for most implementation work. Prefer the narrower setting when it covers the job: a build that only fetches dependencies runs in `workspace-write` with `[sandbox_workspace_write] network_access = true`, and a single path outside the workspace belongs in `writable_roots`. Reach for `danger-full-access` when the work ranges across the machine.

## Verification

The parent remains responsible for the integrated result. Inspect the agent thread's actual output, review the diff, run the acceptance checks, and clean up worktrees. A returned summary is useful orientation; it is not the verification.

## References

- [Subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents)
- [Profiles](https://learn.chatgpt.com/docs/config-file/config-advanced#profiles)
- [Configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference)
