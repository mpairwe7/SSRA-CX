# ADR-057: TLS at the Entrance, and Networks That Follow the Connections

- **Status:** Accepted
- **Date:** 2027-01-01
- **Deciders:** SSRA Assist engineering
- **Reversal Cost:** Low. No production stack runs yet.
- **Linked Open Questions:** `OQ-003`
- **References:** [ADR-048](./0048-limits-for-visitors-and-verified-callers.md), [ADR-054](./0054-production-data-services-that-start.md), [Configuration runbook](../runbooks/configuration.md#let-visitors-in)

---

## 1. Problem Statement

The documents promised four things about the entrance (nginx) and the networks that the files did not do:

- **Limits for each visitor.** nginx counted by the address of the connection. Behind a load balancer, all visitors shared one limit, and the services were told the address of the load balancer.
- **TLS.** nginx spoke plain HTTP only, also in production. A template for TLS existed, but nothing used it.
- **Separate networks.** The production overlay named four networks, but every service also stayed on the one network of the base file, because Compose joins the lists of two files. The public web server could open connections to PostgreSQL, Valkey and NATS.
- **Known listeners.** Nothing compared the ports that the stacks open with a list that somebody approved.

## 2. Options Considered

- **Address of a visitor.** Trusting a number of proxies, as the web server does, is not possible in nginx. PROXY protocol needs a load balancer that speaks it, and nobody has chosen one. Chosen: the operator names the addresses of the proxies. The file in the repository names none.
- **IPv6.** One connection often has a whole network of 64 bits. A limit for each address would be none. Chosen: one limit for each such network, as the web server already counts.
- **TLS.** A certificate that the stack makes for itself would start always, and nobody would notice that the real one is missing. Chosen: no certificate, no start.
- **Networks.** `!override` in the overlay would remove a network, but podman-compose 1.3.0 and our checks do not know it. Chosen: the base file has the networks, so both stacks are the same. The overlay adds only the names of the bridges for the firewall.
- **List of listeners.** A list of ports alone does not say why a service is on a network. Chosen: the list names who uses each port on which network. The networks and the firewall rules are compared with it.

## 3. Decision

**Address of a visitor**

- `SSRA_EDGE_TRUSTED_PROXIES_FILE` names a file with lines such as `set_real_ip_from 192.0.2.10;`. Only from these addresses does nginx believe `X-Forwarded-For`. It takes the last entry that is not such a proxy.
- The limits use this address. nginx sends it on as the only entry of `X-Forwarded-For`, so the production stack sets `SSRA_TRUSTED_PROXY_HOPS` to 1 itself.

**TLS**

- `infra/edge/tls.conf` opens port 8443 with TLS 1.3 only. The certificate comes from the folder of `SSRA_EDGE_TLS_DIR`. Without it nginx does not start.
- The operator chooses the address with `SSRA_EDGE_TLS_ADDRESS`. Its default is `127.0.0.1`.
- Plain HTTP stays on port 8088 of this computer, for the health check and for tests.
- HSTS comes from nginx, over TLS only and for this one host. It has no `includeSubDomains` and no `preload`, because the domain belongs to others too. nginx removes the header that the web servers send.

**Networks**

| Network | Who is on it | Way out |
|---|---|---|
| `edge_net` | The entrance, both web servers and the channel gateway | Yes |
| `auth_net` | The entrance and Keycloak | No |
| `app_net` | The public web server, the core API, the runtime and the probes | No |
| `ai_net` | The runtime, the gateway and the models | No |
| `data_net` | PostgreSQL, its log archiver, Valkey, NATS, Keycloak, the runtime, the gateway and the stop switches | No |
| `ops_net` | Collector, metrics, logs, traces, alerts and the services that are measured | No |

- `sovereign_internal_net` is gone. No service is on both `edge_net` and `data_net`.
- The core API is not on `data_net`, because its code opens no connection to a data service. The staff console is on `edge_net` only. A test fails when that changes.
- The gateway has no way out, as before. It reaches only a model in the stack. `tools/configure.py check --target production` names an address outside it. A model elsewhere needs a decision of SSRA (`OQ-004`) and a change of these files.
- `infra/edge/nftables-sovereign.conf` lets through only TLS from other computers to the entrance, and in each network only the ports that are used there. Nothing goes from one network to another, and `edge_net` loses its way out as well.

**Listeners**

- `infra/security/listeners.yaml` has every port that a Compose file publishes or exposes, with who uses it and why. `tools/verify_supply_chain_and_signatures.py` (`task lint`) fails when a file and the list differ, in either direction. It also fails when a port other than the one for TLS is published outside `127.0.0.1`, when a service is on a network without a connection there, and when the firewall rules differ.
- Keycloak runs without a cluster (`KC_CACHE: local`), because the stack has only one. As a member of a cluster it also opened the ports 7800 and 57800.

## 4. Consequences

- A new connection between two services needs a line in `infra/security/listeners.yaml`, or `task lint` fails.
- Docker opens a published port only for a service on a network with a way out. The ports of Keycloak and of the core API therefore no longer open with Docker, as was already so for PostgreSQL, Valkey, NATS and Prometheus. Use `docker compose exec` instead. Podman opens them.
- A load balancer in front has to speak TLS to the entrance and to send `X-Forwarded-For`.
- A second Keycloak needs the cluster again (`ispn`), with its two ports in the list.
- Keycloak has no way out. So it can reach neither a national identity provider nor the addresses at which the web servers hear that a session has ended (`backchannel.logout.url` in the realm files). Nothing uses either today: the provider is switched off, and no session comes from Keycloak yet (`OQ-005`). Who builds that sign-in adds both connections to the networks and to the list, and gives the web servers the key for the check (`KEYCLOAK_LOGOUT_PUBLIC_KEY`). A test fails when the provider is switched on without a way out.
- After a renewal of the certificate, somebody has to tell nginx (`nginx -s reload`).
- The host name, the authority for the certificate and the load balancer are open (`OQ-003`). Nothing here assumes them.

## 5. Confirmation

- `tools/drill_edge.py` (`task stack:drill`, CI job `production-data`) starts the entrance from the production files with a certificate for that run. Small servers stand in for the services behind it, for PostgreSQL and for Valkey. It checks TLS, the limits with and without a named proxy, the closed routes, a streaming answer, the networks, a new certificate and a missing key. On 2027-01-01 it passed with Podman 5.4.2 and with Docker in the CI job.
- Both drills compare the ports that the started services really open with the list. That is how the two ports of Keycloak were found.
- `libs/ssra_security/tests/test_edge_and_network_tiers.py`: the same rules without containers.
- `libs/ssra_security/tests/test_settings_catalogue.py`: the faults that the check of the settings finds.
- `nft -c` accepts the firewall file. It was not loaded on a computer with the running stack.
