pid_file = "/run/openbao-agent/openbao-agent.pid"

vault {
  address = "https://openbao.internal.ssra.gov.ss:8200"
  ca_cert = "/etc/ssra-pki/openbao-ca.crt"
}

# The agent runs as root. Each secret gets the group of its folder, which the services are in, and no
# service can write it: docs/runbooks/configuration.md says how to make the folder.
auto_auth {
  method "jwt" {
    mount_path = "auth/spiffe"
    config = {
      path = "/run/spire/sockets/jwt_svid.token"
      role = "ssra-workload-runtime"
    }
  }

  sink "file" {
    config = {
      path = "/run/ssra-secrets/openbao_token"
      mode = 0440
    }
  }
}

template {
  destination = "/run/ssra-secrets/postgres_password"
  perms       = "0440"
  contents    = "{{ with secret \"secret/data/ssra/prod/postgres\" }}{{ .Data.data.password }}{{ end }}"
}

template {
  destination = "/run/ssra-secrets/keycloak_admin_password"
  perms       = "0440"
  contents    = "{{ with secret \"secret/data/ssra/prod/keycloak\" }}{{ .Data.data.bootstrap_admin_password }}{{ end }}"
}

template {
  destination = "/run/ssra-secrets/openbao_transit_key"
  perms       = "0440"
  contents    = "{{ with secret \"secret/data/ssra/prod/transit\" }}{{ .Data.data.key }}{{ end }}"
}

template {
  destination = "/run/ssra-secrets/valkey_password"
  perms       = "0440"
  contents    = "{{ with secret \"secret/data/ssra/prod/valkey\" }}{{ .Data.data.password }}{{ end }}"
}

# Only the operator can stop something. The services read the stops and cannot change them (ADR-055).
# The operator keeps the password. Here is only its SHA-256, because services hold a token that may
# read this place.
template {
  destination          = "/run/ssra-secrets/valkey_acl"
  perms                = "0440"
  error_on_missing_key = true
  contents             = "{{ with secret \"secret/data/ssra/prod/valkey\" }}user default off\nuser ssra on >{{ .Data.data.password }} ~ssra:sec:* %R~ssra:stop:* +set +get +exists +getdel +eval +incrby +expire +hgetall +ping\nuser operator on #{{ .Data.data.operator_password_sha256 }} ~ssra:stop:* +hset +hdel +hgetall +ping\n{{ end }}"
}

# Start-up secrets of agentgateway, agent-runtime and channel-gateway. At least 32 characters each.
template {
  destination          = "/run/ssra-secrets/gateway_internal_token"
  perms                = "0440"
  error_on_missing_key = true
  contents             = "{{ with secret \"secret/data/ssra/prod/runtime\" }}{{ .Data.data.gateway_internal_token }}{{ end }}"
}

template {
  destination          = "/run/ssra-secrets/confirm_hmac_secret"
  perms                = "0440"
  error_on_missing_key = true
  contents             = "{{ with secret \"secret/data/ssra/prod/runtime\" }}{{ .Data.data.confirm_hmac_secret }}{{ end }}"
}

template {
  destination          = "/run/ssra-secrets/flag_hmac_secret"
  perms                = "0440"
  error_on_missing_key = true
  contents             = "{{ with secret \"secret/data/ssra/prod/runtime\" }}{{ .Data.data.flag_hmac_secret }}{{ end }}"
}

template {
  destination          = "/run/ssra-secrets/token_exchange_secret"
  perms                = "0440"
  error_on_missing_key = true
  contents             = "{{ with secret \"secret/data/ssra/prod/runtime\" }}{{ .Data.data.token_exchange_secret }}{{ end }}"
}

template {
  destination          = "/run/ssra-secrets/channel_webhook_secret"
  perms                = "0440"
  error_on_missing_key = true
  contents             = "{{ with secret \"secret/data/ssra/prod/runtime\" }}{{ .Data.data.channel_webhook_secret }}{{ end }}"
}

template {
  destination          = "/run/ssra-secrets/metrics_token"
  perms                = "0440"
  error_on_missing_key = true
  contents             = "{{ with secret \"secret/data/ssra/prod/runtime\" }}{{ .Data.data.metrics_token }}{{ end }}"
}

template {
  destination          = "/run/ssra-secrets/oidc_signing_private_key_pem"
  perms                = "0440"
  error_on_missing_key = true
  contents             = "{{ with secret \"secret/data/ssra/prod/runtime\" }}{{ .Data.data.oidc_signing_private_key_pem }}{{ end }}"
}

template {
  destination = "/run/ssra-pki/valkey/valkey.crt"
  perms       = "0444"
  contents    = "{{ with pkiCert \"pki_int/issue/ssra-internal-24h\" \"common_name=valkey\" \"ttl=24h\" }}{{ .Cert }}\n{{ .CA }}{{ .Key | writeToFile \"/run/ssra-pki/valkey/valkey.key\" \"999\" \"999\" \"0400\" }}{{ .CA | writeToFile \"/run/ssra-pki/valkey/ca.crt\" \"\" \"\" \"0444\" }}{{ end }}"
}

template {
  destination = "/run/ssra-pki/postgres/postgres.crt"
  perms       = "0444"
  contents    = "{{ with pkiCert \"pki_int/issue/ssra-internal-24h\" \"common_name=postgres\" \"ttl=24h\" }}{{ .Cert }}\n{{ .CA }}{{ .Key | writeToFile \"/run/ssra-pki/postgres/postgres.key\" \"999\" \"999\" \"0400\" }}{{ .CA | writeToFile \"/run/ssra-pki/postgres/ca.crt\" \"\" \"\" \"0444\" }}{{ end }}"
}

template {
  destination = "/run/ssra-pki/nats/nats.crt"
  perms       = "0444"
  contents    = "{{ with pkiCert \"pki_int/issue/ssra-internal-24h\" \"common_name=nats\" \"ttl=24h\" }}{{ .Cert }}\n{{ .CA }}{{ .Key | writeToFile \"/run/ssra-pki/nats/nats.key\" \"10001\" \"10001\" \"0400\" }}{{ .CA | writeToFile \"/run/ssra-pki/nats/ca.crt\" \"\" \"\" \"0444\" }}{{ end }}"
}

template {
  destination = "/run/ssra-pki/api/client.crt"
  perms       = "0444"
  contents    = "{{ with pkiCert \"pki_int/issue/ssra-internal-24h\" \"common_name=api\" \"ttl=24h\" }}{{ .Cert }}\n{{ .CA }}{{ .Key | writeToFile \"/run/ssra-pki/api/client.key\" \"10001\" \"10001\" \"0400\" }}{{ .CA | writeToFile \"/run/ssra-pki/api/ca.crt\" \"\" \"\" \"0444\" }}{{ end }}"
}

template {
  destination = "/run/ssra-pki/agent-runtime/client.crt"
  perms       = "0444"
  contents    = "{{ with pkiCert \"pki_int/issue/ssra-internal-24h\" \"common_name=agent-runtime\" \"ttl=24h\" }}{{ .Cert }}\n{{ .CA }}{{ .Key | writeToFile \"/run/ssra-pki/agent-runtime/client.key\" \"10001\" \"10001\" \"0400\" }}{{ .CA | writeToFile \"/run/ssra-pki/agent-runtime/ca.crt\" \"\" \"\" \"0444\" }}{{ end }}"
}

template {
  destination = "/run/ssra-pki/agentgateway/client.crt"
  perms       = "0444"
  contents    = "{{ with pkiCert \"pki_int/issue/ssra-internal-24h\" \"common_name=agentgateway\" \"ttl=24h\" }}{{ .Cert }}\n{{ .CA }}{{ .Key | writeToFile \"/run/ssra-pki/agentgateway/client.key\" \"10001\" \"10001\" \"0400\" }}{{ .CA | writeToFile \"/run/ssra-pki/agentgateway/ca.crt\" \"\" \"\" \"0444\" }}{{ end }}"
}

# The PostgreSQL driver of Keycloak reads a key in the PKCS #8 form only.
template {
  destination = "/run/ssra-pki/keycloak/client.crt"
  perms       = "0444"
  contents    = "{{ with pkiCert \"pki_int/issue/ssra-internal-24h\" \"common_name=keycloak\" \"ttl=24h\" \"private_key_format=pkcs8\" }}{{ .Cert }}\n{{ .CA }}{{ .Key | writeToFile \"/run/ssra-pki/keycloak/client.key\" \"10001\" \"10001\" \"0400\" }}{{ .CA | writeToFile \"/run/ssra-pki/keycloak/ca.crt\" \"\" \"\" \"0444\" }}{{ end }}"
}

template {
  destination = "/run/ssra-pki/switches/client.crt"
  perms       = "0444"
  contents    = "{{ with pkiCert \"pki_int/issue/ssra-internal-24h\" \"common_name=switches\" \"ttl=24h\" }}{{ .Cert }}\n{{ .CA }}{{ .Key | writeToFile \"/run/ssra-pki/switches/client.key\" \"10001\" \"10001\" \"0400\" }}{{ .CA | writeToFile \"/run/ssra-pki/switches/ca.crt\" \"\" \"\" \"0444\" }}{{ end }}"
}

# Used when documents are read (docs/runbooks/document-reading.md).
template {
  destination = "/run/ssra-pki/document-reader/client.crt"
  perms       = "0444"
  contents    = "{{ with pkiCert \"pki_int/issue/ssra-internal-24h\" \"common_name=document-reader\" \"ttl=24h\" }}{{ .Cert }}\n{{ .CA }}{{ .Key | writeToFile \"/run/ssra-pki/document-reader/client.key\" \"10001\" \"10001\" \"0400\" }}{{ .CA | writeToFile \"/run/ssra-pki/document-reader/ca.crt\" \"\" \"\" \"0444\" }}{{ end }}"
}

template {
  destination = "/run/ssra-pki/wal-archiver/wal-archiver.crt"
  perms       = "0444"
  contents    = "{{ with pkiCert \"pki_int/issue/ssra-internal-24h\" \"common_name=ssra\" \"ttl=24h\" }}{{ .Cert }}\n{{ .CA }}{{ .Key | writeToFile \"/run/ssra-pki/wal-archiver/wal-archiver.key\" \"999\" \"999\" \"0400\" }}{{ .CA | writeToFile \"/run/ssra-pki/wal-archiver/ca.crt\" \"\" \"\" \"0444\" }}{{ end }}"
}

template {
  destination = "/run/ssra-pki/otel-collector/client.crt"
  perms       = "0444"
  contents    = "{{ with pkiCert \"pki_int/issue/ssra-internal-24h\" \"common_name=otel-collector\" \"ttl=24h\" }}{{ .Cert }}\n{{ .CA }}{{ .Key | writeToFile \"/run/ssra-pki/otel-collector/client.key\" \"10001\" \"10001\" \"0400\" }}{{ .CA | writeToFile \"/run/ssra-pki/otel-collector/ca.crt\" \"\" \"\" \"0444\" }}{{ end }}"
}

template {
  destination = "/run/ssra-pki/prometheus/client.crt"
  perms       = "0444"
  contents    = "{{ with pkiCert \"pki_int/issue/ssra-internal-24h\" \"common_name=prometheus\" \"ttl=24h\" }}{{ .Cert }}\n{{ .CA }}{{ .Key | writeToFile \"/run/ssra-pki/prometheus/client.key\" \"65534\" \"65534\" \"0400\" }}{{ .CA | writeToFile \"/run/ssra-pki/prometheus/ca.crt\" \"\" \"\" \"0444\" }}{{ end }}"
}

template {
  destination = "/run/ssra-pki/loki/loki.crt"
  perms       = "0444"
  contents    = "{{ with pkiCert \"pki_int/issue/ssra-internal-24h\" \"common_name=loki\" \"ttl=24h\" }}{{ .Cert }}\n{{ .CA }}{{ .Key | writeToFile \"/run/ssra-pki/loki/loki.key\" \"10001\" \"10001\" \"0400\" }}{{ .CA | writeToFile \"/run/ssra-pki/loki/ca.crt\" \"\" \"\" \"0444\" }}{{ end }}"
}

template {
  destination = "/run/ssra-pki/tempo/tempo.crt"
  perms       = "0444"
  contents    = "{{ with pkiCert \"pki_int/issue/ssra-internal-24h\" \"common_name=tempo\" \"ttl=24h\" }}{{ .Cert }}\n{{ .CA }}{{ .Key | writeToFile \"/run/ssra-pki/tempo/tempo.key\" \"10001\" \"10001\" \"0400\" }}{{ .CA | writeToFile \"/run/ssra-pki/tempo/ca.crt\" \"\" \"\" \"0444\" }}{{ end }}"
}
