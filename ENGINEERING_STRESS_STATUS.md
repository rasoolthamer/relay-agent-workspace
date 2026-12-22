# Relay autonomous engineering stress test status

## Implemented in Relay

- Opt-in isolated Python project workflow with a file plan, incremental file generation, checkpointed source, sandboxed pytest and benchmark verification, repair edits, and ZIP download after verified completion.
- Retry now preserves generated project files, model route, token accounting and repair history for engineering runs.
- Coding runs can use an authorized configured model, an independently configured token and cost budget, and configured model fallbacks when a provider returns HTTP 429.
- Repair context includes the failing source file and test log. Full-file replacement is available when a small exact edit cannot express the correction.
- The verifier now re-runs after automatic repairs, validates cross-file test contracts before accepting generated files, and tolerates malformed source while constructing repair context.
- Windows AppContainer runner executes project code with restricted access. The backend test suite and frontend build pass.

## Actual stress test execution

The original 1,000-task autonomous software engineering prompt was submitted anew to Relay in separate databases. Orca's free route returned a capacity error. Gemini 2.5 Flash returned HTTP 404. Gemini 3 Flash Preview generated project files and was resumed repeatedly with preserved files and context. The latest run (`work/engineering-test20.db`) generated all nine source files and reached isolated pytest.

On the latest run, isolated pytest found generated scheduler lifecycle and subprocess state problems. Relay applied several automatic repairs and re-ran pytest, but two tests still observed tasks stuck in `RUNNING`. The run then hit the configured project budget at about 370k model tokens. Relay did not finish the benchmark or produce a verified project ZIP. No agent-generated 1,000-task performance result is claimed.

## Verified Relay checks

- Backend: `121 passed, 2 skipped`.
- Ruff: passed on changed backend modules.
- Mypy: passed on changed backend modules.
- Frontend: TypeScript and Vite build passed.

## Remaining blocker

The available provider routes did not yield a correct distributed execution project within the bounded repair cycles. The fallback model's generated scheduler did not start tasks under the app's test lifecycle, and its tests cover only four cases rather than the full required stress matrix. A stronger working model route or additional task decomposition and contract checks are needed before Relay can honestly pass the original test autonomously.
