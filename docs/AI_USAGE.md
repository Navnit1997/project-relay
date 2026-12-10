# AI Usage Declaration (`docs/AI_USAGE.md`)

## Tools & Models Used
- **Assistant:** Antigravity coding agent (powered by Gemini).
- **Usage:** Used to scaffold the project structure, SQL migration with PostgreSQL RLS policies, Pydantic contracts, agent modules, model gateway, CLI commands, documentation, and the offline `pytest` suite (~90% of initial boilerplate and module code generated with assistant, reviewed and verified via tests).
- **Runtime Models:** Zero paid APIs used. Application runtime targets local Ollama open-weight models (`qwen2.5:1.5b`, `qwen2.5:3b`, `nomic-embed-text`).

## Example Where Assistant Output Needed Correction
1. **Editable package build order:** The initial `pyproject.toml` declared `readme = "README.md"` before `README.md` was created, causing `uv sync` (`hatchling.build.build_editable`) to fail with `OSError: Readme file does not exist: README.md`. Caught immediately during the first `uv sync` test run and resolved by writing `README.md` before building.
2. **Harbor clinical checker precision:** Care was needed in `HARBOR_FORBIDDEN_MEDICAL_TERMS` (`src/relay/config.py`) so medical/dosage advice like `ibuprofen`, `mg`, `diagnosis`, and `infection` are blocked by `DeterministicChecker`, while benign KB-required phrases from `HD-KB-05` (`on-duty dentist`, `clinic emergency line`) remain permitted. Verified with targeted unit tests in `tests/test_checker.py`.
