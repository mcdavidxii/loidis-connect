# Loidis Connect

Loidis Connect is the care management platform for Loidis Care Services Ltd, a CQC-regulated home care provider in Dorset. See `README.md` and `docs/` for the current phase and plan.

## Secrets and confidential data

- Never open, read, search, print, copy, or summarize `.env`, `.env.*`, or any file containing credentials, tokens, passwords, or keys. Do not inspect environment variables for secret values. Existing application code may load secrets at runtime. If work depends on a secret, ask the user for a safe way to proceed without disclosing it.
- Treat everything in `private/` and `data/`, including `data/private/`, as confidential. This includes documents, spreadsheets, their contents, and anything derived from them. Keep this material local. Never upload it, send it to an external service or AI tool, include it in a web query, or publish it. Exclude these paths from broad searches and any tooling that could expose their contents.
- Keep client and carer data within the project. Never put it in chat replies, issues, pull requests, commit messages, logs, error reports, or Git. Use synthetic data in tests and examples. For debugging, use field names, safe aggregate counts, and synthetic identifiers. Omit real names, addresses, contact details, health information, and identifiers.
- Apply these restrictions to subagents, scripts, and tools as well as your own work.

## Integration and care safeguards

- CareLineLive is read-only. Use only `GET` requests. Do not write code or run commands that make `POST`, `PUT`, `PATCH`, or `DELETE` requests to its API, including tests and dry runs. Any proposed write requires explicit approval from the user in chat before implementation or execution.
- AI and the rota engine may suggest changes. A person must approve before anything is published. Automated workflows must never change care plans or medication records.
- Verify regulatory, clinical, and compliance claims. Flag uncertainty when a claim cannot be verified.

## Working in this repository

- Plan the work, document meaningful decisions and their trade-offs in `docs/DECISIONS.md`, then build.
- Keep `docs/` in sync with the implementation.
- Follow the security baseline in `docs/COMPLIANCE.md` for all code, including role-based access, audit logging of personal-data access, encryption, and keeping secrets out of the repository.
