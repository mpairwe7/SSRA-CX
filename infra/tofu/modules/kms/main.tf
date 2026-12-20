variable "environment" {
  type        = string
  description = "Target sovereign environment (dev, staging, prod, dr)"
}

variable "transit_rotation_period_days" {
  type        = number
  default     = 90
  description = "Automatic OpenBao Transit key rotation window in days"
}

variable "internal_mtls_cert_ttl_hours" {
  type        = number
  default     = 24
  description = "Short-lived internal mTLS leaf certificate TTL issued by OpenBao PKI"
}

output "kms_auto_unseal_policy" {
  value = {
    environment              = var.environment
    auto_unseal_backend      = "sovereign-pkcs11-hsm"
    transit_key_type         = "aes256-gcm96"
    transit_rotation_days    = var.transit_rotation_period_days
    internal_pki_ttl_hours   = var.internal_mtls_cert_ttl_hours
    audit_log_destination    = "worm-s3-object-lock"
    spiffe_workload_identity = true
  }
}
