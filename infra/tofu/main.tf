terraform {
  required_version = ">= 1.8.0"
  encryption {
    key_provider "pbkdf2" "state_passphrase" {
      passphrase = var.state_encryption_passphrase
    }
    method "aes_gcm" "state_cipher" {
      keys = key_provider.pbkdf2.state_passphrase
    }
    state {
      method   = method.aes_gcm.state_cipher
      enforced = true
    }
    plan {
      method   = method.aes_gcm.state_cipher
      enforced = true
    }
  }
}

variable "environment" {
  type        = string
  default     = "dev"
  description = "Target environment (dev, staging, prod, dr)"
}

variable "region" {
  type        = string
  default     = "ss-juba-nca-1"
  description = "In-country National Communication Authority (NCA) data centre region"
}

variable "state_encryption_passphrase" {
  type        = string
  sensitive   = true
  description = "OpenTofu 1.8+ AES-256-GCM state & plan encryption passphrase supplied by HSM/OpenBao"

  validation {
    condition     = length(var.state_encryption_passphrase) >= 32
    error_message = "state_encryption_passphrase must be at least 32 characters."
  }
}

module "network" {
  source      = "./modules/network"
  environment = var.environment
}

module "kms" {
  source      = "./modules/kms"
  environment = var.environment
}

module "storage" {
  source      = "./modules/storage"
  environment = var.environment
}

output "sovereign_security_posture" {
  value = {
    region         = var.region
    network_mode   = module.network.cluster_network_policy_mode
    subnets        = module.network.microsegmented_subnets
    kms_policy     = module.kms.kms_auto_unseal_policy
    worm_lock_mode = module.storage.audit_bucket_object_lock
  }
}
