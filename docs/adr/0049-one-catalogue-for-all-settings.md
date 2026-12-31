# ADR-049: One Catalogue for All Settings

- **Status:** Accepted
- **Date:** 2026-12-31
- **Deciders:** Project owner (asked on 2026-12-31 for the settings to be made through `.env` files and dashboards), SSRA Assist engineering
- **Reversal Cost:** Low. The services read the same variables as before.
- **Linked Open Questions:** `OQ-001`, `OQ-003`, `OQ-004`, `OQ-005`, `OQ-009`, `OQ-010`, `OQ-014`, `OQ-015`, `OQ-016`, `OQ-018`, `OQ-026`
- **References:** [Configuration runbook](../runbooks/configuration.md), [`infra/config/settings.yaml`](../../infra/config/settings.yaml)

---

## 1. Problem Statement

The code read more than 250 settings and `.env.example` named 89 of them. Some of those 89 were read by nothing. The base and production Compose files pass on only the names that they list, so a line in `.env` could look right and do nothing. Nobody could check a production file before the start.

## 2. Options Considered

No other option is on record.

## 3. Decision

- `infra/config/settings.yaml` lists every setting that a person can choose, once: what it does, its values, its value for the local stack, for production and for the public demo, and the open question that it waits for. Names that the images set for themselves are listed apart.
- `.env.example`, `.env.production.example` and the tables of the [runbook](../runbooks/configuration.md) are written from the catalogue by `task gen`.
- `tools/configure.py check` names what is wrong in a settings file. For production it also runs the check that the services run when they start, and it names each setting that production does not pass on.
- `tools/configure.py secrets` makes the random secrets that are missing. It never replaces a file. No command prints the value of a secret.
- The production stack sets `SSRA_SOVEREIGN_MODE` and `HF_HUB_OFFLINE` itself. A `.env` file cannot switch them off.
- `.env.example` now leaves `FLAG_CLOUDFLARE_FALLBACK` off. With it on, recordings leave the country as soon as somebody adds a Cloudflare key.

## 4. Consequences

- A new setting needs an entry in the catalogue, or a test fails.
- Settings do not open production. A person has to approve the start after SSRA has answered the open questions, and the check says which ones they are.
- Whoever can open the secrets folder can read the files in it. Compose mounts a file with the permissions that it has on the host, and the services run under several user numbers. So the folder is closed to other users, and the files in it are not.
- The names are found by a search in the code. A name that is put together while the program runs is not found.

## 5. Confirmation

`libs/ssra_security/tests/test_settings_catalogue.py` compares the catalogue with the code and with the written files, and checks that faults are named without their values. `libs/ssra_security/tests/test_compose_secrets.py` starts from the production Compose files and finds the sovereign mode on.
