# ADR-054: Production Data Services That Start, and a Drill That Shows It

- **Status:** Accepted
- **Date:** 2027-01-01
- **Deciders:** SSRA Assist engineering
- **Reversal Cost:** Low. No production stack runs yet, so there is no data to move.
- **Linked Open Questions:** `OQ-003`, `OQ-014`
- **References:** [ADR-049](./0049-one-catalogue-for-all-settings.md), [ADR-053](./0053-images-that-exist-and-a-realm-that-keycloak-accepts.md), [Configuration runbook](../runbooks/configuration.md)

---

## 1. Problem Statement

Nobody had ever started the production overlay. Started with synthetic certificates and secrets on 2027-01-01, only NATS ran. The others failed for these reasons:

| Service | What happened |
|---|---|
| PostgreSQL, Valkey, Keycloak | The OpenBao agent writes the secrets for root only, with mode `0400`. The services run as 999 and 10001 and could not read them. |
| PostgreSQL, Valkey | Docker gives a new volume to root. Valkey stopped. PostgreSQL ran and looked healthy, but could not archive its log. |
| Log archiver | PostgreSQL had no rule for a replication client from another container. |
| Keycloak | Its temporary folder belonged to root. The heap option was `1024m`, which Java takes for the name of a class. A password with `${` or `$$` in it got lost. |

PostgreSQL also took the password over a connection without TLS, and trusted every client inside its own container without a password.

## 2. Options Considered

- **Owners of the volumes.** Giving the services more privileges, or starting them as root, would weaken them. A folder that the image already gives to the service exists for Valkey, but not for the archive of PostgreSQL. Chosen: one service that runs once, has one privilege and no network, and ends.
- **Clients of PostgreSQL.** A rule for the archiver alone would be the smallest change. But then the password alone would open the database to every service on the network. Chosen: a certificate for everybody, as Valkey, NATS and the gateway already ask for.
- **Secret files.** One owner does not fit, because PostgreSQL (999) and Keycloak (10001) read the same password. Mode `0444` would fit, but opens the file to all. Chosen: a group for the services that read secrets.
- **The drill.** podman-compose 1.3.0 joins two files in another way than Docker does. Chosen: the drill joins them itself and starts the same file with both.

## 3. Decision

- `data-volume-owners` gives the four data volumes to user 999 before PostgreSQL, the archiver and Valkey start. It is the only service that runs as root. It may only change owners (`CHOWN`).
- `infra/postgres/pg_hba.conf` decides who may connect to PostgreSQL. There is no connection without TLS and none without a certificate of the internal authority. The log goes only to the certificate with the name `ssra`, which the archiver has. Everybody else also needs the password. Keycloak gets a certificate of its own.
- The agent writes each secret with mode `0440`, and the file takes over the group of its folder, 10001. PostgreSQL, Valkey and Prometheus are in this group too. The [runbook](../runbooks/configuration.md#who-may-read-the-files) says how to make the folder. `tools/configure.py check --target production` names a file that a service cannot read, a key that others can read, and an authority without its root.
- The health check of PostgreSQL goes over TCP and TLS. The old one already said "ready" during the first set-up.
- `tools/drill_production_data.py` (`task stack:drill`) starts the five services from the two Compose files. It makes the certificates and secrets as `infra/openbao/openbao-agent.hcl` describes them, for this run only. It checks who is let in, that a log segment arrives at both places, that Valkey keeps a value over a restart, and that Keycloak has the realm. Then it removes everything. CI runs it with Docker (job `production-data`).

## 4. Consequences

- A new client of PostgreSQL needs a certificate from the agent.
- Secrets are readable for a group and no longer for root alone. Only root can open their folder.
- PostgreSQL, Valkey and NATS read their certificates when they start. The agent renews the files every day, and nothing tells the services. Until that is solved, somebody has to restart them each day.
- The authority `ca.crt` has to hold the root. With an intermediate authority alone, PostgreSQL and Valkey refused every certificate.
- The drill does not show that production works. The OpenBao agent, the services of this repository, the limits for processors and a restore from the log are not part of it.
- The overlay stays closed where SSRA has not decided. Nothing here opens it.

## 5. Confirmation

- `tools/drill_production_data.py`. On 2027-01-01 it passed with Podman 5.4.2, with new volumes and with volumes that root owned first. It had not run with Docker when this was written.
- `libs/ssra_security/tests/test_production_data_stack.py`: the owners of the volumes, the rules of PostgreSQL, who can read which file, the access list of Valkey against the commands of the replay store, and the passwords of Keycloak.
- `libs/ssra_security/tests/test_settings_catalogue.py`: the faults that the check finds.
