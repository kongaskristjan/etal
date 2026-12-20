# Instructions for AI agents

## Prompts

- Ask questions before implementation, especially regarding
  - the core task to be solved
  - UX decisions
  - agent performance affecting questions
- Questions are questions and tasks are tasks. Don't take questions as hints for a task, though you may ask for explicit confirmation
- Prefer questions through the AskUserQuestion form

## Worktrees and sub-agents

- Main agent: communicating with the human, high level planning, answering questions and basic research for asking them.
- Sub-agents (only your general agent, not the ones specified in this project): implementation, review and testing.
- Each sub-agent implements, verifies and commits in its own worktree, then merges the current branch into its own, resolves conflicts and re-runs the tests, so the main agent only has to fast-forward.
- The main agent assigns each sub-agent its own server port. The sub-agent runs the app with `PORT=<port> make run` to avoid port clashes.
- Each sub-agent keeps its logs, screenshots and build output in its own scratchpad subfolder, named by the main agent.
- Sub-agents stop only the processes they started (by port or PID), never with a broad `pkill`.
- For claude: use Opus for sub-agents. Codex can continue using Astra sub-agents.

## Code quality

- Notify the user if you see clearly redundant or suboptimal architecture and ask for refactor
- Refactor smaller issues yourself (eg. duplicated code, too long function functions)
- Avoid verbose comments
- Avoid redundant tests
- Keep unit tests fast
- Every setting, table column and other non-obvious field in the UI has a question mark icon next to it with a hoverable tooltip
- Manually test frontend changes in a browser with the Playwright CLI
  - Use `playwright-cli`, not Playwright scripts
  - Each sub-agent uses its own session: `playwright-cli -s=<name> ...`, and closes it when done

## Documentation

- The repository should contain the following .md files
  - `AGENTS.md` - agent instructions (don't modify unless told so)
  - `PLAN.md` - high level overview of the final project.
  - `ARCHITECTURE.md` - high level architecture. Contains directory/file/object structure as well as non-trivial algorithm descriptions. Prefer simple mermaid diagrams to walls of text. No smaller implementation details. (entirely maintained by agents. Keep it up to date but don't bloat it. Fill in the directory/file structure as we implement stuff.)
  - `README.md` - human readable short description + getting started (only modify together with human interfaces)
- Code comments
  - Most files should have a leading docstring explaining what this file does
  - Large/complex functions can have multi-line docstrings, simpler perhaps a single-line docstring and trivial ones should skip it altogether
  - A complex statement or bigger block inside a function may warrant comments, depending on the situation
- All documentation and comments should explain the current state. History is unimportant.

## Commit discipline

- Every user requested change should be accompanied by a commit. Don't ask for permission, just do it as the last step.
  - If multiple unrelated changes are requested within one prompt, then separate commits should be created.
- Most commits should include corresponding test additions or changes.
  - There is no log for fixes, the markdown files and comments are for the current state
- Never push unless explicitly commanded so.

## Misc

- When waiting task to finish (eg. tests etc), avoid endlessly polling for the finish
- Keep shell commands short and single-purpose, as long compound commands interrupt the human with a permission prompt
  - Clean up after yourself, but run a deleting command (eg. `rm -rf`) on its own with an explicit path, not inside a `&&` chain or with a bare glob
  - Use absolute paths instead of chaining `cd`
  - Put longer logic into a script file in the scratchpad instead of an inline one-liner
