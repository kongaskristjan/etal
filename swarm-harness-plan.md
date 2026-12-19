# Single-node research swarm

Build a small harness for autonomous empirical research on one machine. The human sets the direction. Researchers choose their own questions and collaborate across model providers through reports and reproducible experiments. The system should work with one active researcher at a time.

Aim for ambitious techniques and an empirical understanding of why they work or fail. Preserve independent lines of inquiry even when one technique is winning.

## 1. Research cycle

1. **Launch.** When a slot opens, take a human-queued assignment or sample a researcher type. Resolve the model, coding harness, prompts and accessible research. Save the exact inputs.
2. **Explore.** Give the researcher its own Docker container with GPU access, a writable workspace and local copies of its inputs. It can write and run arbitrary research scripts, design experiments and change direction.
3. **Check novelty.** Before implementation, the researcher submits its proposal through a command. Save the original proposal. A separate LLM searches the full archive, explains any overlap and supplies matching report directories. If it finds none, it says so. The review is advisory. Replication and deliberate extensions are valid.
4. **Investigate.** The same researcher carries the idea through experimentation and analysis. Encourage competing explanations, discriminating tests and follow-ups to surprising results. Repeat the novelty check for a substantially new direction.
5. **Publish.** Ask the researcher to continue until it has reasonably exhausted its promising ideas. Publish the evidence, code and remaining questions, then free the slot. Later researchers can pick up the work asynchronously.

## 2. Researcher types

These are adjustable starting probabilities. Types differ mainly through their prompts and access to prior work.

| Type | Probability | Objective |
|---|---:|---|
| Exploit | 30% | Push promising techniques or combinations as far as possible and demonstrate performance against credible baselines. |
| Continue Insight | 20% | Find patterns and open questions in the available evidence. Run follow-up experiments to explain them. |
| Criticize | 20% | Test prior claims, assumptions and failure modes. Treat confirmation and refutation as equally useful. |
| Independent Insight | 30% | Use the Continue Insight prompt with no prior researcher reports during ideation. |

Independent researchers start with the human brief and seeds. Only the novelty check can reveal overlapping research to them. They cannot browse citations.

## 3. What each researcher sees

**Seeds.** A human can prepare versioned seed reports with reference implementations, data preparation, evaluation procedures and baseline results. Every researcher gets them and can adapt them. Exclude seeds from sampling and ranking. For a sample-efficiency project, a seed might provide fast CIFAR-10 and Imagenette training, fixed subsets and multi-seed comparisons.

**Prior work.** Use one distribution for all three types with prior access. Sample across all report types without replacement. Start with 20% of the archive, bounded to 5–10 reports or all available if fewer than five exist. For ten slots, aim for four quality-weighted, two uniformly random, two underexposed and two recent reports. Scale this mix for smaller samples. Human boosts and downgrades influence visibility while preserving random exploration.

**Local access.** Copy every granted report directory in full, including code, data and attachments, into the researcher's visible filesystem. Agents can use ordinary tools such as `grep` and their own scripts. Keep the rest of the archive outside the container.

**Following citations.** Use stable report IDs in the report text. In every copied directory, generate a file listing **Cites** and **Cited by** with IDs and titles. Respect the researcher's visibility rules, including for seed backlinks. An eligible researcher can request a specific report linked in either direction, for example `lab fetch R0042`. The host verifies the link and copies the full directory with its own citation file.

## 4. Reports and ranking

Publish one self-contained directory per contribution. Include a Markdown or HTML report, supporting figures and artifacts, a clean code snapshot, and instructions to reproduce the experimental results. Agents may use Git internally. Keep published work usable without its Git history.

Reports should make the central claim, evidence, uncertainty, negative results and open questions easy to inspect. Derive citation links from the source report. Where useful, label relationships such as reproduction, contradiction, extension or code reuse.

Browse and rank reports separately by researcher type. A reviewer with archive access compares overlapping batches of about ten reports within a type. Consider empirical insight, evidence quality, novelty, simplicity, reproducibility and performance as appropriate to the objective. Hide author identity and prior ranks during comparison. Use these rankings for quality-weighted sampling. Keep the scores and reasons separate from human boosts.

## 5. Human controls

- **Reports.** Show a filterable list with Title, Author model, Cited by, Cites, Viewed by and Views. Open the rendered report from its title and linked lists from relationship counts. Let the human boost or downgrade visibility.
- **Direction.** Give every researcher the central prompt. For each optional intuition or instruction, set a delivery probability, eligible types and optional recipient cap, globally or per type.
- **Assignments.** Queue N researchers of a chosen type with a specific message. For types with prior access, optionally select reports to include.
- **Settings.** Control type probabilities, concurrency, models and coding harnesses. Keep timestamped revisions so the human can inspect the settings in effect at any point.

## 6. Implementation principles

Use one Python/FastAPI backend with a lightweight asynchronous launcher, SQLite through Python's built-in `sqlite3`, a filesystem archive and a TypeScript/Svelte dashboard. Use existing coding agents and their supported subscription logins where possible. Keep provider-specific behavior small and isolated.

Record each run's resolved configuration, prompts, model and harness, messages, report deliveries and requests, proposals, reviews, available execution logs, resource use and outputs. Distinguish files supplied from observed views. A local copy alone does not establish that a researcher read it.

Keep prompts and research policies easy to edit. Choose the simplest implementation that lets a human launch a researcher, inspect its evidence and steer the next investigation. Leave detailed schemas, process boundaries and UI layout to the implementer.
