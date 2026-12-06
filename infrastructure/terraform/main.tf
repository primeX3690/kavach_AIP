# Skeleton: provisions the namespace on an existing air-gapped cluster (no cloud provider).
terraform {
  required_providers {
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "~> 2.30"
    }
  }
}

provider "kubernetes" {
  config_path = var.kubeconfig
}

resource "kubernetes_namespace" "kavach" {
  metadata {
    name = "kavach"
    labels = {
      "istio-injection" = "enabled"
    }
  }
}
