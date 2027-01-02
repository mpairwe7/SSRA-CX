# Set Up and Change the System's Settings

`infra/config/settings.yaml` lists every setting once. The templates and the tables below are written from it ([ADR-049](../adr/0049-one-catalogue-for-all-settings.md)).

## Set up the local stack

```bash
task settings:init     # writes .env with random passwords; an existing .env stays as it is
task settings:check    # names what is wrong, never a value
```

The Compose files read `.env` in the main folder. The GPU stack passes every line on to the runtime, the gateway, the core API, the two web servers and the data stores. The speech and text models get only what the file lists for them. The base stack and the production stack pass on only the names that their files list. The last column below says where a setting works.

## Set up a production stack

1. Copy `.env.production.example` to `.env.production` and fill in the empty lines. A line that ends in `_FILE` takes the path of a file.
2. Make the folder for the secrets before the OpenBao agent starts, and let the agent write into it:

   ```bash
   sudo install -d -o root -g 10001 -m 2700 /run/ssra-secrets
   ```

   `/run` is empty after a restart of the computer. Then make the folder again.

   Without OpenBao, for example on a test server, make the secrets with:

   ```bash
   uv run python tools/configure.py secrets /run/ssra-secrets
   ```

   A file that exists is never replaced. `openbao_token` and `valkey_acl` come from OpenBao and from the Valkey administrator. The text of `valkey_acl` is in `infra/openbao/openbao-agent.hcl`.
   The operator who may stop a tool or a channel makes a password of their own. Put the line that this prints into the field `operator_password_sha256` of `secret/data/ssra/prod/valkey`. Never put the password itself there, because the services can read that place:

   ```bash
   sudo sh -c 'umask 227; cd /run/ssra-secrets && openssl rand -hex 32 | tr -d "\n" > valkey_operator_password && sha256sum < valkey_operator_password | cut -d" " -f1'
   ```

   Keep a copy of this password where the operators keep their own, for example in their password manager. After a restart of the computer the folder is empty, and without the password nobody can stop anything. Practise this too. To write the password back, paste it after this command and press Enter:

   ```bash
   sudo bash -c 'umask 227; cd /run/ssra-secrets && read -rs p && printf %s "$p" > valkey_operator_password'
   ```

   If it is lost, remove the file and make a new password as above, put its new line into OpenBao, wait until the agent has written `valkey_acl` again, and restart Valkey.
3. Put the certificates of the services into the folder of `SSRA_PKI_DIR`, one folder for each service. The [restore runbook](./dr-restore-drill.md) names them, and the OpenBao agent writes them. Look at [who may read the files](#who-may-read-the-files).
4. Put the certificate for visitors in its place ([how](#let-visitors-in)). Without it the entrance does not start.
5. Check the settings as the user who can open the folder of the secrets:

   ```bash
   uv run python tools/configure.py check --target production --env-file .env.production
   ```

   `WRONG` is a fault to correct. `DECIDE` is a setting that is switched on although SSRA has not decided about it: switch it off. `CLOSED` names what keeps production closed whatever the settings are.
6. Start the stack:

   ```bash
   docker compose --env-file .env.production -f infra/compose/docker-compose.yml -f infra/compose/docker-compose.prod.yml --profile prod up -d --wait
   ```

   Use Docker Compose for this. podman-compose 1.3.0 does not know the form `${NAME:+text}`, which two services need.

   Prometheus and Alertmanager start with it. Send a test alert and see it arrive before you rely on it.
7. Say that nothing has to be stopped. Until then, only public answers work ([what the command does](./README.md#2-emergency-kill-switches-model-tool-channel)):

   ```bash
   docker compose --env-file .env.production -f infra/compose/docker-compose.yml -f infra/compose/docker-compose.prod.yml --profile operator run --rm switches confirm --by "your name"
   ```

PostgreSQL, Valkey and NATS read their certificates when they start. The agent renews the files every day, and a certificate is valid for 24 hours. Restart the three services each day, because nothing does that on its own yet.

The database log is copied to a second volume on the same computer only. Until SSRA has chosen a place for backups (OQ-003), copy both volumes to another computer yourself.

Production answers 503 until SSRA has answered the questions that the check names and has approved the start. Do not set `SSRA_RUNTIME_MODE=reference` to get around this: it would serve synthetic data to taxpayers.

### Let visitors in

The entrance (nginx) takes visitors with TLS 1.3 on port 8443. SSRA has not yet chosen the host name, the authority for the certificate and the load balancer (OQ-003).

1. Put `tls.crt` and `tls.key` into the folder of `SSRA_EDGE_TLS_DIR`. `tls.crt` holds the certificate, followed by its chain:

   ```bash
   sudo install -d -m 755 /run/ssra-edge-tls
   sudo install -m 444 tls.crt /run/ssra-edge-tls/tls.crt
   sudo install -o 101 -g 101 -m 400 tls.key /run/ssra-edge-tls/tls.key
   ```

   `/run` is empty after a restart of the computer. Choose another folder if nothing fills it again.
2. Set `SSRA_EDGE_TLS_ADDRESS` to the address of this computer at which visitors or the load balancer arrive. While it is `127.0.0.1`, nobody from outside gets in.
3. Is a load balancer or another proxy in front? It has to speak TLS to the entrance and to send `X-Forwarded-For`. Copy `infra/edge/trusted-proxies.conf`, add one line for each address of the proxy, and put the full path of the copy into `SSRA_EDGE_TRUSTED_PROXIES_FILE`. Never name a network from which visitors come, and not the address of the Docker network itself: both would let visitors invent an address.
4. After the start, ask 60 times from one computer. Some of the answers have to be `429`:

   ```bash
   curl -s -o /dev/null -w '%{http_code}\n' 'https://HOST/signin?[1-60]' | sort | uniq -c
   ```

   Ask once from another computer at the same time. If that one gets `429` too, the entrance does not see the addresses of the visitors: look at step 3.

After a renewal, replace the two files in the folder and tell nginx:

```bash
docker compose --env-file .env.production -f infra/compose/docker-compose.yml -f infra/compose/docker-compose.prod.yml exec edge-gateway nginx -s reload
```

After a change of the file with the proxies, start the entrance anew with `up -d --force-recreate edge-gateway` instead.

The entrance also answers without TLS at `127.0.0.1:8088`, for the computer itself only. An older `.env.production` may still have `SSRA_EDGE_PORT=8443`, which is now the port for TLS.

The [restore runbook](./dr-restore-drill.md) loads the firewall rules. Every port and every connection is in `infra/security/listeners.yaml` ([ADR-057](../adr/0057-entrance-and-network-tiers.md)).

### Who may read the files

Docker mounts a file with the owner and the mode that it has on this computer.

| Files | Owner and group | Mode |
|---|---|---|
| Secrets that the OpenBao agent writes | `root:10001`. The group comes from the folder of step 2 | `0440` |
| Secrets that `tools/configure.py secrets` writes | You. Only you can open the folder | `0444` |
| The file of `SSRA_ALERTMANAGER_WEBHOOK_FILE` | `65534` | `0400` |
| Keys (`*.key`) in the folders `postgres`, `wal-archiver` and `valkey` | `999` | `0400` |
| Keys in the folder `prometheus` | `65534` | `0400` |
| `tls.key` in the folder of `SSRA_EDGE_TLS_DIR` | `101` | `0400` |
| Keys in all other folders | `10001` | `0400` |
| Certificates (`*.crt`) and `identity-jwks.json` | Anybody | `0444` |

`ca.crt` has to hold the authority that signed itself, or PostgreSQL and Valkey refuse every certificate. The agent writes only the authority `pki_int`. If another authority has signed that one, change the templates in `infra/openbao/openbao-agent.hcl` so that they write both, because the agent renews the file every day.

The check names every file that does not fit this table. It does not see whether a certificate has run out or has the wrong name.

### Try the data services and the entrance first

```bash
task stack:drill
```

The drill starts PostgreSQL, its log archiver, Valkey, NATS and Keycloak from the production files, with certificates and secrets that it makes for this run. It checks them and removes everything again. Then it does the same with the entrance and small servers behind it ([ADR-057](../adr/0057-entrance-and-network-tiers.md)). It takes a few minutes, opens no port and does not touch a running stack. It needs Docker, or Podman with podman-compose. CI runs it for every change ([ADR-054](../adr/0054-production-data-services-that-start.md)).

## Change the public demo

The demo takes its settings from the dashboard of the Hugging Face Space (Settings, "Variables and secrets"), or from the command line:

```bash
uv run python tools/configure.py template space > space.env
hf spaces variables add <owner>/<space> --env-file space.env
```

A change restarts the Space. Put a secret under "Secrets" and never under "Variables", because everybody can read a variable. A value in the dashboard wins over the one in the image, also after the next deployment.

## Change a feature flag

The flags in `ai/policies/feature-flags.yaml` belong to the code and change through a pull request. The page "Flags" of the staff console shows samples only, until staff can sign in (OQ-014).

## Add a setting

Add it to `infra/config/settings.yaml` and run `task gen`. A test fails when the code reads a name that is not listed there.

## All settings

<!-- settings: written by tools/configure.py -->

### Mode and logs

| Setting | What it does | Values | Works in |
|---|---|---|---|
| `SSRA_RUNTIME_MODE` | `reference` serves synthetic data for tests and the public demo. Anything else, also a missing value, is production, which stays closed until it is approved. The Compose files set it, so it has no place in `.env`. | `production`, `reference` | GPU stack, Space dashboard |
| `SSRA_ENV` | Name of the environment. A name other than development switches the production start-up checks on, and a request then needs a signed identity token to act for a taxpayer. | `development`, `staging`, `production` | GPU stack |
| `APP_ENV` | Used when `SSRA_ENV` is empty. | `development`, `staging`, `production` | GPU stack |
| `SSRA_SOVEREIGN_MODE` | Refuses to start with keys of cloud AI services, or with model addresses outside the local network. The production stack always sets it. | switch | GPU stack |
| `LOG_FORMAT` | `json` keeps thread, trace and audit ids in each line. | `json`, `text` | GPU stack, base stack, production stack, Space dashboard |
| `LOG_LEVEL` | Least important kind of message that is logged. | `DEBUG`, `INFO`, `WARNING`, `ERROR` | GPU stack, base stack, production stack, Space dashboard |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Collector for traces and metrics. The production stack sets its own. | address | GPU stack, base stack |
| `OTEL_INSTRUMENTATION_GENAI_CAPTURE_CONTENT` | Keeps questions and answers out of traces. | `NO_CONTENT` | GPU stack, base stack, production stack |
| `STORE_RAW_PROMPTS` | Would store questions unmasked. Production refuses it. | switch | GPU stack |
| `SSRA_ALERTMANAGER_WEBHOOK_FILE` | File with the address that receives alerts. Without it nobody is told. |  | base stack, production stack |

### Passwords and keys

Never commit these. `python tools/configure.py secrets DIR` makes the random ones. Give the file form (`NAME_FILE`) where there is one.

| Setting | What it does | Values | Works in |
|---|---|---|---|
| `POSTGRES_PASSWORD` or `SSRA_POSTGRES_PASSWORD_FILE` | Password of the database. | secret | GPU stack, base stack, production stack |
| `KEYCLOAK_ADMIN_PASSWORD` or `SSRA_KEYCLOAK_ADMIN_PASSWORD_FILE` | First administrator of the sign-in service. Replace that account by personal ones after the first start. | secret | base stack, production stack |
| `SSRA_CONFIRM_HMAC_SECRET` or `SSRA_CONFIRM_HMAC_SECRET_FILE` | Signs the confirmation of an action. The key that proves which words may be read aloud is made from it (ADR-0068). | secret | GPU stack, production stack |
| `SSRA_FLAG_HMAC_SECRET` or `SSRA_FLAG_HMAC_SECRET_FILE` | Signs changes of feature flags. | secret | GPU stack, production stack |
| `SSRA_TOKEN_EXCHANGE_SECRET` or `SSRA_TOKEN_EXCHANGE_SECRET_FILE` | Signs the short tokens for tools. | secret | GPU stack, production stack |
| `SSRA_CHANNEL_WEBHOOK_SECRET` or `SSRA_CHANNEL_WEBHOOK_SECRET_FILE` | Checks that a message really comes from the channel provider. | secret | production stack |
| `SSRA_METRICS_TOKEN` or `SSRA_METRICS_TOKEN_FILE` | Needed to read `/metrics`. | secret | GPU stack, base stack, production stack |
| `METRICS_TOKEN` | Older name of `SSRA_METRICS_TOKEN`. | secret | GPU stack |
| `SSRA_GATEWAY_INTERNAL_TOKEN` or `SSRA_GATEWAY_INTERNAL_TOKEN_FILE` | The runtime shows it to the gateway. | secret | GPU stack, base stack, production stack |
| `SSRA_OIDC_SIGNING_PRIVATE_KEY_PEM` or `SSRA_OIDC_SIGNING_PRIVATE_KEY_PEM_FILE` | Private key with which the web server signs in to the sign-in service. | secret | GPU stack, production stack |
| `SSRA_OPENBAO_TRANSIT_KEY` or `SSRA_OPENBAO_TRANSIT_KEY_FILE` | Encrypts fields when no OpenBao server is used. | secret | GPU stack, production stack |
| `OPENBAO_TOKEN` or `SSRA_OPENBAO_TOKEN_FILE` | Token for the OpenBao server. OpenBao issues it. | secret | GPU stack, production stack |
| `SSRA_VALKEY_PASSWORD` or `SSRA_VALKEY_PASSWORD_FILE` | Password for Valkey. The same password must be in the access list. | secret | GPU stack, production stack |
| `SSRA_VALKEY_ACL_FILE` | Access list of Valkey. |  | production stack |
| `SSRA_VALKEY_OPERATOR_PASSWORD_FILE` | File with the password of the operator who may stop a tool, a channel or a model (`docs/runbooks/README.md`, section 2). The operator makes it. OpenBao and the services do not have it. |  | production stack |
| `SSRA_AUDIT_HMAC_KEY` | Signs the digests of turns in the log. | secret | GPU stack |
| `SSRA_VOICE_CARRYOVER_HMAC_KEY` | Signs the link that continues a call as text. Without it that link is off. | secret | GPU stack |
| `OPENBAO_ADDR` | Address of the OpenBao server. | address | GPU stack, production stack |
| `SSRA_PKI_DIR` | Folder with the certificates of the internal services. |  | production stack, documents overlay |

### Answers and the text model

| Setting | What it does | Values | Works in |
|---|---|---|---|
| `SSRA_LLM_COMPOSE_MODE` | `off` answers word for word from the approved source. `rephrase` lets the model word the answer. A check of words cannot prove that the meaning is kept. Production waits for OQ-018. | `off`, `rephrase` | GPU stack, base stack, production stack, Space dashboard |
| `SSRA_LLM_GATEWAY_URL` | Address of the gateway for the text model. The GPU stack sets it. Without it no model is asked. In production it starts with `https://`. | address | GPU stack, base stack, production stack |
| `SSRA_LLM_UPSTREAM_URL` | Where the gateway finds the text model. | address | GPU stack, base stack, production stack |
| `SSRA_LLM_UPSTREAM_API_KEY` | Key that the gateway shows to the text model. | secret | GPU stack |
| `SSRA_LLM_MODEL` | Name of the text model. |  | GPU stack, base stack, production stack |
| `SSRA_LLM_TIMEOUT_SECONDS` | How long an answer may wait for the model. | number | GPU stack |
| `SSRA_LLM_UPSTREAM_TIMEOUT_SECONDS` | How long the gateway waits for the model. | number | GPU stack |
| `SSRA_LLM_MAX_TOKENS` | Longest model answer that the runtime asks for. | integer | GPU stack |
| `SSRA_LLM_MAX_TOKENS_CAP` | Longest model answer that the gateway allows. | integer | GPU stack |
| `SSRA_LLM_INPUT_COST_PER_1K_USD` | Price of 1,000 tokens read. Write 0 if the model costs nothing per token. In production the gateway calls no model while it is missing. | number | GPU stack, base stack, production stack |
| `SSRA_LLM_OUTPUT_COST_PER_1K_USD` | Price of 1,000 tokens written, with the same rules. | number | GPU stack, base stack, production stack |
| `SSRA_GATEWAY_DAILY_USD_CAP` | The most that all model calls of a day may cost together, 150 USD if it is empty. | number | GPU stack, base stack, production stack |
| `SSRA_LLM_DAILY_TOKENS_PER_CONVERSATION` | The most tokens that one conversation may use in a day, 100,000 if it is empty. | integer | GPU stack, base stack, production stack |
| `SSRA_LLM_UNVERIFIED_LOCALES` | Languages in which model answers are kept although nothing can check them, such as `din,bfa`. |  | GPU stack |
| `LLM_TRUST_REMOTE_CODE` | Would run code that comes with a model. Production refuses it. | switch | GPU stack |
| `SSRA_GATEWAY_ROUTES_FILE` | List of routes of the gateway. |  | base stack, production stack |

### Check of the found sections (ADR-041)

Read `docs/runbooks/tax-ontology-and-evidence-decisions.md` first.

| Setting | What it does | Values | Works in |
|---|---|---|---|
| `SSRA_DECISION_MODE` | `shadow` only logs what the check would do. `enforce` lets it drop or reorder sections. Production waits for OQ-026. | `off`, `shadow`, `enforce` | GPU stack, base stack, production stack, Space dashboard |
| `SSRA_DECISION_GATEWAY_URL` | Address of the gateway for the check. In production it starts with `https://`. | address | GPU stack, base stack, production stack |
| `SSRA_DECISION_UPSTREAM_URL` | Where the gateway finds the decision model. | address | GPU stack, base stack, production stack |
| `SSRA_DECISION_ALLOW_HOSTED` | `1` allows a decision model outside the local network. Questions then leave the country. Production waits for OQ-004. | switch | GPU stack, base stack, production stack |
| `SSRA_DECISION_MODEL` | Name of the decision model. |  | GPU stack, base stack, production stack |
| `SSRA_DECISION_LOCALES` | Languages whose questions are checked. |  | GPU stack, base stack, production stack |
| `SSRA_DECISION_TIMEOUT_SECONDS` | How long an answer may wait for the check. | number | GPU stack, base stack, production stack |
| `SSRA_DECISION_UPSTREAM_API_KEY` or `SSRA_DECISION_UPSTREAM_API_KEY_FILE` | Key of the decision service. | secret | GPU stack |

### Reading of documents (ADR-058)

Used only with the overlay `infra/compose/docker-compose.documents.yml`, and in production also with `infra/compose/docker-compose.documents.prod.yml`. Production also needs the approval of SSRA and a malware scanner. Steps: [document reading](./document-reading.md).

| Setting | What it does | Values | Works in |
|---|---|---|---|
| `SSRA_DOCUMENT_READING` | `on` lets visitors have a document read. It is read and not kept. The image of the R&D demo has it on for evaluation (ADR-059), and `off`, set in the Space, lasts over restarts. Production waits for OQ-017. | `off`, `on` | GPU stack, documents overlay, Space dashboard |
| `SSRA_DOCUMENT_READING_APPROVAL` | Reference of the written approval by SSRA, at least six characters with a digit. Without it, `on` has no effect in production. Production waits for OQ-017. |  | GPU stack, documents overlay |
| `SSRA_DOCUMENT_SCANNER_ADDRESS` | `host:port` of a ClamAV server (`clamd`) in the local network. Without it the route stays closed in production. In reference mode the answer then says that the file was not scanned. Production waits for OQ-017. |  | GPU stack, documents overlay |
| `SSRA_DOCUMENT_SCANNER_MAX_AGE_DAYS` | Oldest virus list that is accepted, in days, at most 30. Default 3. | integer | GPU stack, documents overlay |
| `SSRA_DOCUMENT_GATEWAY_URL` | Address of the gateway for the core API. | address | GPU stack, documents overlay |
| `SSRA_DOCUMENT_GATEWAY_TOKEN` or `SSRA_DOCUMENT_GATEWAY_TOKEN_FILE` | The core API shows it to the gateway. It opens the document route only. | secret | GPU stack, documents overlay |
| `SSRA_DOCUMENT_READER_TOKEN` or `SSRA_DOCUMENT_READER_TOKEN_FILE` | The gateway shows it to the document reader. | secret | documents overlay |
| `SSRA_DOCUMENT_READER_URL` | Where the gateway finds the document reader. Only addresses of the local network are accepted. In the overlay the default is its own reader. Outside reference mode the address has to start with https://. | address | GPU stack, documents overlay |
| `SSRA_DOCUMENT_MAX_PAGES` | Pages that are read of one document, at most 20. Default 5, and 2 in the R&D demo. | integer | GPU stack, documents overlay, Space dashboard |
| `SSRA_DOCUMENT_PAGES_PER_DAY` | Pages that all visitors together may have read in a day. Default 2000. | integer | GPU stack, documents overlay |
| `SSRA_DOCUMENT_CONCURRENCY` | Documents that one gateway process passes on at the same time. Default 2. One reader reads one document at a time. | integer | GPU stack, documents overlay |
| `SSRA_DOCUMENT_TIMEOUT_SECONDS` | How long one document may take, at most 90 seconds. Default 90. | integer | GPU stack, documents overlay |
| `SSRA_DOCUMENT_READER_THREADS` | Processor threads of the reader. Default 2. | integer | documents overlay |
| `SSRA_DOCUMENT_MODELS_HOST_DIR` | Folder on this computer with the model files. `python tools/fetch_document_models.py DIR` fills it. |  | documents overlay |

### Tools that act for a taxpayer

| Setting | What it does | Values | Works in |
|---|---|---|---|
| `SSRA_ENABLE_UPSTREAM_T3_TCC` | `1` opens requests for a tax clearance certificate. Production waits for OQ-001. | `0`, `1` | GPU stack |
| `SSRA_ENABLE_UPSTREAM_T3_PAYMENT_REF` | `1` opens the making of payment references. Production waits for OQ-006. | `0`, `1` | GPU stack |
| `SSRA_MCP_TRANSPORT` | `http` sends tool calls through the gateway. The production stack sets it. | `http` | GPU stack |
| `SSRA_STEP_GRANTS` | At the gateway: `enforce` refuses a tool call that belongs to no plan, and `observe` only counts it. Both need `SSRA_GATEWAY_INTERNAL_TOKEN`. Outside reference mode it always refuses (ADR-062). A tool that no skill uses is refused in both modes (ADR-067). | `observe`, `enforce` | GPU stack, base stack, production stack |
| `SSRA_GATEWAY_PERSONAL_READS_IN_TEN_MINUTES` | At the gateway: the most personal records that one person, or one conversation, may read in ten minutes, 40 if it is empty. 40 is a starting value that the security team sets (`OQ-032`). It counts and refuses as `SSRA_STEP_GRANTS` says (ADR-067). | integer | GPU stack, base stack, production stack |
| `SSRA_GATEWAY_WRITES_IN_TEN_MINUTES` | The same for actions such as a case or an appointment, 5 if it is empty. 5 is a starting value too. | integer | GPU stack, base stack, production stack |
| `SSRA_AGENTGATEWAY_URL` | Address of the gateway for tool calls. The production stack sets it. | address | GPU stack |

### Voice

| Setting | What it does | Values | Works in |
|---|---|---|---|
| `SSRA_LOCAL_ASR_URL` | Speech recognition in the local network. | address | GPU stack |
| `SSRA_LOCAL_ASR_TIMEOUT_SECONDS` | How long to wait for it. | number | GPU stack |
| `SSRA_LOCAL_TTS_URL` | Speech output in the local network. | address | GPU stack |
| `SSRA_LOCAL_TTS_TIMEOUT_SECONDS` | How long to wait for it. | number | GPU stack |
| `ORPHEUS_TTS_URL` | Older name for the speech output, used when `SSRA_LOCAL_TTS_URL` is empty. | address | GPU stack |
| `SSRA_LOCAL_TTS_TIER2_ENABLED` | `0` leaves the second speech output out of the Space. | switch | Space dashboard |
| `SSRA_LOCAL_TTS_TIER2_URL` | Second speech output, for when the first one fails. | address | GPU stack |
| `SSRA_LOCAL_TTS_TIER2_TIMEOUT_SECONDS` | How long to wait for it. | number | GPU stack |
| `SSRA_VOICE_SESSION_IDLE_TTL_SECONDS` | Ends a call after this time without a word. | number | GPU stack |
| `SSRA_VOICE_SILENT_SESSION_TTL_SECONDS` | Ends a call in which nobody has spoken yet after this time. Default 120, and never longer than `SSRA_VOICE_SESSION_IDLE_TTL_SECONDS`. | number | GPU stack, base stack, production stack, Space dashboard |
| `SSRA_ASR_MAX_AUDIO_SECONDS` | Longest recording, in seconds, that the local speech recognition accepts. Default 20. A recording that it refuses as too long is not sent to the cloud speech. Neither is a WAV over 20 seconds, whatever this value is. | number | Space dashboard |
| `SSRA_ASR_MAX_DECODE_SECONDS` | Time limit, in seconds, for one recording in the local speech recognition. Default 18. It is checked before the model starts and after each segment. A segment that has started is always finished, so the work can take longer. | number | Space dashboard |
| `SSRA_ASR_ENABLED` | `0` leaves the local speech recognition out of the Space. | switch | Space dashboard |
| `SSRA_LOCAL_TTS_ENABLED` | `0` leaves the local speech output out of the Space. | switch | Space dashboard |
| `SSRA_SUNFLOWER_ENABLED` | `0` leaves the text model out of the Space. | switch | Space dashboard |
| `SSRA_ORPHEUS_2VCPU_MAX_CHARS` | Longest text that the speech model reads on a small machine: a number, or `auto`. |  | Space dashboard |

### Speech in the cloud, only when the local speech fails

Recordings and texts leave the country. The production stack does not pass these names on, so this stays off there (OQ-004).

| Setting | What it does | Values | Works in |
|---|---|---|---|
| `FLAG_CLOUDFLARE_FALLBACK` | Switches the cloud speech on. A recording goes there only with the yes of the speaker (ADR-0068). Production waits for OQ-004. | switch | GPU stack, Space dashboard |
| `SSRA_OQ004_CLOUD_SPEECH_APPROVED` | Says that SSRA has approved the cloud speech. Production waits for OQ-004. | switch | GPU stack |
| `CLOUDFLARE_ACCOUNT_ID` | Cloudflare account. |  | GPU stack, Space dashboard |
| `CLOUDFLARE_API_TOKEN` | Token for that account. | secret | GPU stack, Space dashboard |
| `CF_AIG_GATEWAY` | Name of the Cloudflare AI gateway. |  | GPU stack, Space dashboard |
| `CF_AIG_TOKEN` | Token for that gateway. | secret | GPU stack, Space dashboard |
| `CF_ALLOW_DIRECT_REST_FALLBACK` | Allows calls that go around that gateway. | switch | GPU stack, Space dashboard |
| `CF_NEURON_DAILY_BUDGET` | Units of cloud speech for one day. | integer | GPU stack, Space dashboard |
| `STT_FALLBACK_BACKEND` | Service for speech recognition. |  | GPU stack, Space dashboard |
| `STT_FALLBACK_MODEL` | First model for speech recognition. |  | GPU stack, Space dashboard |
| `STT_FALLBACK_MODEL_2` | Second model for speech recognition. |  | GPU stack, Space dashboard |
| `TTS_FALLBACK_BACKEND` | Service for speech output. |  | GPU stack, Space dashboard |
| `TTS_FALLBACK_MODEL` | First model for speech output. |  | GPU stack, Space dashboard |
| `TTS_FALLBACK_MODEL_2` | Second model for speech output. |  | GPU stack, Space dashboard |
| `GEMINI_API_KEY` | Last resort for speech on the public demo. | secret | GPU stack, Space dashboard |

### Sign-in, consoles and web pages

| Setting | What it does | Values | Works in |
|---|---|---|---|
| `KC_HOSTNAME` | Public address of the sign-in service. Production waits for OQ-014. | address | production stack |
| `KC_BOOTSTRAP_ADMIN_USERNAME` | Name of the first administrator. |  | base stack, production stack |
| `KC_BOOTSTRAP_ADMIN_PASSWORD` | Replaces `KEYCLOAK_ADMIN_PASSWORD` when it is set. | secret | base stack |
| `KEYCLOAK_ADMIN` | Older name for the first administrator. |  | base stack, production stack |
| `KEYCLOAK_LOGOUT_PUBLIC_KEY` | Public key with which the web server checks a sign-out that the sign-in service sends. |  | GPU stack |
| `SSRA_IDENTITY_ISSUER` | Identity provider that signs who a caller is: the exact `iss` of its tokens. Without it, nobody can act for a taxpayer in production. The production stack reads the public keys from `identity-jwks.json` in the folders `agent-runtime` and `agentgateway` of `SSRA_PKI_DIR`. Production waits for OQ-005. | address | GPU stack, production stack |
| `INTERNAL_API_URL` | Where the web server finds the core API. | address | GPU stack |
| `INTERNAL_RUNTIME_URL` | Where the web server finds the runtime. | address | GPU stack |
| `PUBLIC_WEB_URL` | Address of the public page, for links in the staff console. | address | GPU stack |
| `NEXT_PUBLIC_WEB_URL` | Older name of `PUBLIC_WEB_URL`. | address | GPU stack |
| `SSRA_HF_SPACE_EMBED` | Allows huggingface.co to show the page in a frame. | switch | GPU stack, Space dashboard |
| `SSRA_KEYCLOAK_USERS_FILE` | Demo accounts, in reference mode only. |  | GPU stack |
| `SSRA_CONSOLE_USERS_FILE` | Demo accounts of the staff console, in reference mode only. |  | GPU stack |
| `SSRA_REVOCATION_STORE_PATH` | File that remembers sessions that were ended. |  | GPU stack |
| `SSRA_FEATURE_FLAGS_OVERRIDE_FILE` | Signed changes of the feature flags in `ai/policies/feature-flags.yaml`. |  | GPU stack |

### Request limits of the public page

The web server applies these to each visitor, except where a line says otherwise. A limit is a whole number from 1. An empty or wrong value means the default.

| Setting | What it does | Values | Works in |
|---|---|---|---|
| `SSRA_TRUSTED_PROXY_HOPS` | Where the web server finds the address of a visitor. The production stack always sets it to 1, because nginx sends one address. Unset: a request with `X-Forwarded-For` meets only the total limits, and sign-in requests of all such visitors share five times the limit of one. `0`: there is no proxy, and the address of the connection counts. `1` to `10`: the entry that many places from the right of `X-Forwarded-For`. With too high a number, visitors can invent their address. | integer | GPU stack, base stack, Space dashboard |
| `SSRA_LIMIT_CONCURRENT_CALLS` | Questions and voice requests that may be open at the same time, for all visitors together. Default 32. | integer | GPU stack, base stack, production stack, Space dashboard |
| `SSRA_LIMIT_CONCURRENT_CALLS_PER_CLIENT` | The same, for one visitor. Default 8. | integer | GPU stack, base stack, production stack, Space dashboard |
| `SSRA_LIMIT_TURNS_BURST` | Questions that may come at once. Default 60. | integer | GPU stack, base stack, production stack, Space dashboard |
| `SSRA_LIMIT_TURNS_PER_MINUTE` | Questions for each minute after that. Default 120. | integer | GPU stack, base stack, production stack, Space dashboard |
| `SSRA_LIMIT_VOICE_BURST` | Voice requests that may come at once. Default 30. | integer | GPU stack, base stack, production stack, Space dashboard |
| `SSRA_LIMIT_VOICE_PER_MINUTE` | Voice requests for each minute after that. Default 60. | integer | GPU stack, base stack, production stack, Space dashboard |
| `SSRA_LIMIT_SIGN_IN_BURST` | Sign-in requests that may come at once. Default 40. | integer | GPU stack, base stack, production stack, Space dashboard |
| `SSRA_LIMIT_SIGN_IN_PER_MINUTE` | Sign-in requests for each minute after that. Default 60. | integer | GPU stack, base stack, production stack, Space dashboard |
| `SSRA_LIMIT_FORGET_BURST` | Requests to delete a conversation, and feedback on answers, that may come at once. Default 20. | integer | GPU stack, base stack, production stack, Space dashboard |
| `SSRA_LIMIT_FORGET_PER_MINUTE` | The same, for each minute after that. Default 30. | integer | GPU stack, base stack, production stack, Space dashboard |
| `SSRA_LIMIT_DOCUMENTS_BURST` | Documents that one visitor may send at once. | integer | GPU stack, base stack, production stack |
| `SSRA_LIMIT_DOCUMENTS_PER_MINUTE` | Documents that one visitor may send in a minute after that. | integer | GPU stack, base stack, production stack |

### Data stores

| Setting | What it does | Values | Works in |
|---|---|---|---|
| `POSTGRES_USER` | User of the database. |  | GPU stack |
| `POSTGRES_DB` | Name of the database. |  | GPU stack |
| `SSRA_POSTGRES_IMAGE` | Database image of the GPU stack. |  | GPU stack |
| `SSRA_MEMORY_VECTOR_BACKEND` | Store for vectors. |  | GPU stack |
| `SSRA_QDRANT_URL` | Address of Qdrant. | address | GPU stack |
| `SSRA_VALKEY_URL` | Address of Valkey. It lets several processes see that a confirmation or a token was used, what an operator has stopped, and how much was spent. Every Compose stack sets it. Production does not start without it. |  | GPU stack, base stack |
| `SSRA_AUDIT_LOG_PATH` | File of the audit log. Without it the log is lost at a restart, and production does not start. In the Compose stacks it has to lie in `/var/lib/ssra-audit`, because only that folder is kept. |  | GPU stack, base stack, production stack |
| `WAL_ARCHIVE_S3_BUCKET` | Has no effect yet. It is meant for copies of the database log outside this computer. Today the log stays on two volumes of the same computer. Production waits for OQ-003. |  | production stack |

### Entrance of the production stack

[Set up a production stack](#let-visitors-in) says how these belong together.

| Setting | What it does | Values | Works in |
|---|---|---|---|
| `SSRA_EDGE_TLS_DIR` | Folder with the certificate for visitors: `tls.crt`, which is the certificate followed by its chain, and `tls.key`. Without them the entrance does not start. |  | production stack |
| `SSRA_EDGE_TLS_ADDRESS` | Address of this computer at which visitors or a load balancer arrive. `127.0.0.1` lets in nobody from outside. |  | production stack |
| `SSRA_EDGE_TRUSTED_PROXIES_FILE` | File with the proxies that may state the address of a visitor, as `set_real_ip_from ADDRESS;`. Empty: no proxy is believed, and behind one all visitors share the limits of one. |  | production stack |

### Ports on this computer

| Setting | What it does | Values | Works in |
|---|---|---|---|
| `SSRA_NGROK_PORT` | Public page, for a tunnel. | integer | GPU stack |
| `SSRA_WEB_PORT` | Public page. | integer | GPU stack |
| `SSRA_CONSOLE_PORT` | Staff console. | integer | GPU stack |
| `SSRA_API_PORT` | Core API. | integer | GPU stack |
| `SSRA_API_PUBLIC_PORT` | Core API, second port. | integer | GPU stack |
| `SSRA_RUNTIME_PORT` | Runtime. | integer | GPU stack |
| `SSRA_ORPHEUS_PORT` | Speech output. | integer | GPU stack |
| `SSRA_SUNFLOWER_PORT` | Text model. | integer | GPU stack |
| `SSRA_SUNFLOWER_FP8_PORT` | Text model on a GPU. | integer | GPU stack |
| `SSRA_REASONER_PORT` | Second text model. | integer | GPU stack |
| `POSTGRES_PORT` | Database. | integer | GPU stack |
| `SSRA_QDRANT_HOST_PORT` | Qdrant. | integer | GPU stack |
| `SSRA_VALKEY_HOST_PORT` | Valkey. | integer | GPU stack |
| `SSRA_EDGE_PORT` | nginx, the entrance of the base and production stack, without TLS. For this computer only. | integer | base stack, production stack |
| `SSRA_EDGE_TLS_PORT` | The entrance of the production stack for visitors, with TLS. | integer | production stack |

### Models and graphics cards of the GPU stack

| Setting | What it does | Values | Works in |
|---|---|---|---|
| `HF_HOME` | Folder with downloaded models. |  | GPU stack |
| `SSRA_HF_CACHE_DIR` | The same folder, as the containers mount it. |  | GPU stack |
| `HF_HUB_OFFLINE` | Models are read from the folder and never downloaded. The production stack always sets it. | switch | GPU stack |
| `TRANSFORMERS_OFFLINE` | The same, for the transformers library. | switch | GPU stack |
| `LLM_BACKEND` | Server that runs the text model. |  | GPU stack |
| `LLM_MODEL` | Model name that the GPU stack gives to the gateway. |  | GPU stack |
| `VLLM_BASE_URL` | Address of the text model in the GPU stack. | address | GPU stack |
| `REASONER_BASE_URL` | Address of the second text model. | address | GPU stack |
| `SSRA_ENABLE_THINKING` | Lets the second model think before it answers. | switch | GPU stack |
| `SSRA_GPU_DEVICE_ID` | Graphics card of the speech recognition. | integer | GPU stack |
| `SUNFLOWER_GPU_ID` | Graphics card of the text model. | integer | GPU stack |
| `REASONER_GPU_ID` | Graphics card of the second text model. | integer | GPU stack |
| `SUNFLOWER_IMAGE` | Image of the text model. |  | GPU stack |
| `SUNFLOWER_IMAGE_TAG` | Tag of that image. |  | GPU stack |
| `SUNFLOWER_IMAGE_TARGET` | `runtime` downloads the model once. `embedded` has it in the image. |  | GPU stack, base stack, production stack |
| `SUNFLOWER_CPUS` | Processors for the text model. | number | GPU stack, base stack, production stack |
| `SUNFLOWER_MEMORY` | Memory for the text model. |  | GPU stack, base stack, production stack |
| `SUNFLOWER_MAX_MODEL_LEN` | Longest text that the model reads. | integer | GPU stack, base stack, production stack |
| `SUNFLOWER_PARALLEL` | Answers that the text model writes at the same time. | integer | GPU stack, base stack |
| `SUNFLOWER_THREADS` | Processor threads of the text model, or `auto`. |  | GPU stack, base stack |
| `SUNFLOWER_LOCAL_MODEL_DIR` | Folder of the full model for `--profile vllm-fp8`. |  | GPU stack |
| `SUNFLOWER_QUANTIZATION` | Number format of that model. |  | GPU stack |
| `SUNFLOWER_KV_CACHE_DTYPE` | Number format of its cache. |  | GPU stack |
| `SUNFLOWER_VLLM_MAX_MODEL_LEN` | Longest text that it reads. | integer | GPU stack |
| `SUNFLOWER_GPU_MEM_UTIL` | Share of the graphics memory that it may use. | number | GPU stack |
| `SUNFLOWER_MAX_NUM_SEQS` | Answers that it writes at the same time. | integer | GPU stack |
| `REASONER_MODEL` | Name of the second text model. |  | GPU stack |
| `REASONER_LOCAL_MODEL_DIR` | Its folder. |  | GPU stack |
| `REASONER_DTYPE` | Its number format. |  | GPU stack |
| `REASONER_KV_CACHE_DTYPE` | Number format of its cache. |  | GPU stack |
| `REASONER_MAX_MODEL_LEN` | Longest text that it reads. | integer | GPU stack |
| `REASONER_GPU_MEM_UTIL` | Share of the graphics memory that it may use. | number | GPU stack |
| `REASONER_MAX_NUM_SEQS` | Answers that it writes at the same time. | integer | GPU stack |
| `WHISPER_SALT_MODEL` | Speech recognition model of the GPU stack. |  | GPU stack |
| `ORPHEUS_CPUS` | Processors for the speech output. | number | GPU stack |
| `ORPHEUS_MEMORY` | Memory for the speech output. |  | GPU stack |
| `SSRA_ORPHEUS_BUILD_TARGET` | Build target of the speech output image. |  | GPU stack |
