variable "environment" {
  type = string
}

variable "vpc_cidr" {
  type    = string
  default = "10.88.0.0/16"
}

variable "egress_default_policy" {
  type    = string
  default = "DENY_ALL"
}

output "cluster_network_policy_mode" {
  value = "deny-all-default-with-mtls"
}

output "microsegmented_subnets" {
  value = {
    edge_net = "10.88.1.0/24"
    auth_net = "10.88.2.0/24"
    app_net  = "10.88.3.0/24"
    data_net = "10.88.4.0/24"
    ai_net   = "10.88.5.0/24"
    ops_net  = "10.88.6.0/24"
  }
}

output "egress_default_policy" {
  value = var.egress_default_policy
}
